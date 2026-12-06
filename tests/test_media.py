"""Public media (docs/media: demo video and poster) must be DEMO mode only: every frame shows the
synthetic-EPC banner, and no frame or metadata holds an EPC address, postcode, real certificate number
or secret. The text checks OCR the frames (ffmpeg + tesseract; skipped if either is missing).
Hits report the frame or file name only."""
import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from retrofit_agent import privacy
from retrofit_agent.config import ROOT, secret
from test_no_epc_addresses import CERTS, epc_identifiers, find_epc_addresses

MEDIA = sorted((ROOT / "docs" / "media").glob("*"))
VIDEOS = [p for p in MEDIA if p.suffix == ".mp4"]
IMAGES = [p for p in MEDIA if p.suffix == ".png"]
HAVE_TOOLS = bool(shutil.which("ffmpeg") and shutil.which("tesseract"))
BANNER = "synthetic epc"
# The banner sits at the top left of the map panel (web/static: .synth-banner), 1280-px-wide capture.
BANNER_CROP = "crop=320:36:185:0,scale=iw*3:ih*3"


def _ffmpeg(src: Path, vf: str, out: Path, fps: str | None = "1") -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    filt = f"fps={fps},{vf}" if fps else vf
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", filt, str(out / "f%04d.png")], check=True)
    return sorted(out.glob("f*.png"))


def _ocr(frames: list[Path], psm: str = "3") -> list[str]:
    env = {**os.environ, "OMP_THREAD_LIMIT": "1"}   # one thread per tesseract; parallel across frames

    def one(f):
        return subprocess.run(["tesseract", str(f), "-", "--psm", psm], capture_output=True, text=True,
                              env=env).stdout
    with ThreadPoolExecutor(8) as ex:
        return list(ex.map(one, frames))


def test_media_present():
    assert VIDEOS and IMAGES, "docs/media should hold demo.mp4 and demo-poster.png"


@pytest.mark.parametrize("path", MEDIA, ids=lambda p: p.name)
def test_no_secret_or_epc_address_in_file_bytes(path):
    """Container metadata and any embedded text (read as bytes)."""
    raw = path.read_bytes().decode("latin-1")
    for name in ("OS_API_KEY", "OPENROUTER_API_KEY", "EPC_BEARER_TOKEN", "POSTGRES_PASSWORD", "RETROFIT_RO_PASSWORD"):
        value = secret(name)
        assert not (value and len(value) >= 8 and value in raw), f"{name} value in {path.name}"
    if CERTS:
        addrs, postcodes = epc_identifiers()
        assert not find_epc_addresses(raw, addrs, postcodes), f"EPC address/postcode bytes in {path.name}"


@pytest.mark.skipif(not HAVE_TOOLS, reason="ffmpeg/tesseract not installed")
@pytest.mark.parametrize("path", MEDIA, ids=lambda p: p.name)
def test_every_frame_shows_the_synthetic_banner(path):
    with tempfile.TemporaryDirectory() as d:
        frames = _ffmpeg(path, BANNER_CROP, Path(d), fps="1" if path.suffix == ".mp4" else None)
        texts = _ocr(frames, psm="7")
    missing = [i for i, t in enumerate(texts) if BANNER not in t.lower()]
    assert frames and not missing, f"{path.name}: no synthetic-EPC banner in frames {missing}"


@pytest.mark.skipif(not HAVE_TOOLS, reason="ffmpeg/tesseract not installed")
@pytest.mark.skipif(not CERTS, reason="no local EPC data")
@pytest.mark.parametrize("path", MEDIA, ids=lambda p: p.name)
def test_no_epc_address_postcode_or_certificate_on_screen(path):
    addrs, postcodes = epc_identifiers()
    with tempfile.TemporaryDirectory() as d:
        frames = _ffmpeg(path, "null", Path(d), fps="1" if path.suffix == ".mp4" else None)
        texts = _ocr(frames)
    hits = []
    for i, t in enumerate(texts):
        flat = " ".join(t.split())
        if find_epc_addresses(flat, addrs, postcodes) or privacy.find_leaks(flat) or privacy.find_leaks(flat.upper()):
            hits.append(i)
    assert frames and not hits, f"{path.name}: EPC identifiers on screen in frames {hits}"
