"""No secret from .env (OS_API_KEY, OPENROUTER_API_KEY, EPC_BEARER_TOKEN) in any tracked or staged file.
Values are read from the environment and never printed; a hit reports the file name only."""
import pytest

from retrofit_agent.config import ROOT, secret
from test_no_epc_addresses import tracked_files

NAMES = ("OS_API_KEY", "OPENROUTER_API_KEY", "EPC_BEARER_TOKEN")


@pytest.mark.parametrize("name", NAMES)
def test_secret_not_in_tracked_files(name):
    value = secret(name)
    if not value or len(value) < 8:
        pytest.skip(f"{name} not set")
    hits = []
    for f in tracked_files():
        try:
            if value in (ROOT / f).read_text():
                hits.append(f)
        except UnicodeDecodeError:
            continue
    assert not hits, f"{name} value found in tracked files: {hits}"
