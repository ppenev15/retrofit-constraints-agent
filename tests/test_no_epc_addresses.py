"""Fails if any git-tracked (or staged) file contains an address from the local EPC data.

Public material may only show UPRNs or street-level aggregates. The check uses the core address
(house number + street, e.g. "7 Example Street") of every fetched EPC certificate, matched
case-insensitively and ignoring commas, not as part of a number range like "4-15 Example Street"
(NHLE entry names, which are open data).
Skipped when data/epc/certs is absent (fresh clone without the EPC token).
"""
import json
import re
import subprocess

import pytest

from retrofit_agent.config import EPC_DIR, ROOT, STUDY_STREETS
from retrofit_agent.listed_match import house_number

CERTS = sorted((EPC_DIR / "certs").glob("*.json")) if (EPC_DIR / "certs").exists() else []


def epc_core_addresses() -> set[str]:
    out = set()
    for p in CERTS:
        d = json.loads(p.read_text())["data"]
        addr = " ".join(filter(None, [d.get(f"address_line_{i}") for i in range(1, 5)]))
        for street in STUDY_STREETS:
            if hn := house_number(addr, street):
                out.add(f"{hn} {street}".lower())
    return out


def tracked_files() -> list[str]:
    git = ["git", "-C", str(ROOT)]
    files = set(subprocess.run(git + ["ls-files"], capture_output=True, text=True, check=True).stdout.split())
    files |= set(subprocess.run(git + ["diff", "--cached", "--name-only"], capture_output=True,
                                text=True, check=True).stdout.split())
    return sorted(f for f in files if (ROOT / f).is_file())


def find_epc_addresses(text: str, addresses: set[str]) -> list[str]:
    hits = set()
    for line in text.splitlines():  # per line, so a CSV row end + next row's street can't combine
        norm = re.sub(r"[\s,]+", " ", line).lower()
        for a in addresses:
            if a in norm and re.search(rf"(?<![\w-]){re.escape(a)}\b", norm):
                hits.add(a)
    return sorted(hits)


def test_detector_catches_and_ignores():
    # synthetic addresses - never put real EPC addresses in tracked files, including here
    addrs = {"7 example street", "15 sample road"}
    assert find_epc_addresses("see 7, Example Street for details", addrs) == ["7 example street"]
    assert find_epc_addresses("NHLE entry '4-15, SAMPLE ROAD'", addrs) == []
    assert find_epc_addresses("107 Example Street", addrs) == []
    assert find_epc_addresses("ROAD,56,7\nEXAMPLE STREET,62", addrs) == []


@pytest.mark.skipif(not CERTS, reason="no local EPC data")
def test_no_committed_file_contains_an_epc_address():
    addrs = epc_core_addresses()
    assert len(addrs) > 100
    leaks = {}
    for f in tracked_files():
        try:
            text = (ROOT / f).read_text()
        except UnicodeDecodeError:
            continue
        if hits := find_epc_addresses(text, addrs):
            leaks[f] = sorted(hits)[:5]
    assert not leaks, f"EPC addresses found in tracked files: {leaks}"
