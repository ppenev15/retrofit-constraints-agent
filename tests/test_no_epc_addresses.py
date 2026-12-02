"""Fails if any git-tracked (or staged) file contains an address or postcode from the local EPC data.

Public material may only show UPRNs or street-level aggregates. The check uses the core address
(house number + street, e.g. "7 Example Street") of every fetched EPC certificate, matched
case-insensitively and ignoring commas, not as part of a number range like "4-15 Example Street"
(NHLE entry names, which are open data).
Skipped when data/epc/certs is absent (fresh clone without the EPC token).
"""
import json
import subprocess

import pytest

from retrofit_agent.config import EPC_DIR, ROOT, STUDY_STREETS
from retrofit_agent.privacy import core_addresses, find_in_text

CERTS = sorted((EPC_DIR / "certs").glob("*.json")) if (EPC_DIR / "certs").exists() else []


def epc_identifiers() -> tuple[frozenset[str], frozenset[str]]:
    """(core addresses, postcodes) of every fetched EPC certificate (same forms as the LLM guard)."""
    cores, postcodes = set(), set()
    for p in CERTS:
        d = json.loads(p.read_text())["data"]
        addr = ", ".join(filter(None, [d.get(f"address_line_{i}") for i in range(1, 5)]))
        street = next((s for s in STUDY_STREETS if s in addr.upper()), None)
        if street:
            cores |= core_addresses(addr, street)
        if d.get("postcode"):
            postcodes.add(d["postcode"].upper())
    return frozenset(cores), frozenset(postcodes)


def tracked_files() -> list[str]:
    git = ["git", "-C", str(ROOT)]
    files = set(subprocess.run(git + ["ls-files"], capture_output=True, text=True, check=True).stdout.split())
    files |= set(subprocess.run(git + ["diff", "--cached", "--name-only"], capture_output=True,
                                text=True, check=True).stdout.split())
    return sorted(f for f in files if (ROOT / f).is_file())


def find_epc_addresses(text: str, addresses, postcodes=frozenset()) -> list[str]:
    return sorted(find_in_text(text, frozenset(addresses), frozenset(postcodes)))


def test_detector_catches_and_ignores():
    # synthetic addresses - never put real EPC addresses in tracked files, including here
    addrs = frozenset({"7 example street", "15 sample road"})
    assert find_epc_addresses("see 7, Example Street for details", addrs) == ["7 example street"]
    assert find_epc_addresses("NHLE entry '4-15, SAMPLE ROAD'", addrs) == []
    assert find_epc_addresses("107 Example Street", addrs) == []
    assert find_epc_addresses("ROAD,56,7\nEXAMPLE STREET,62", addrs) == []
    assert find_epc_addresses("near zz9 9zz", addrs, {"ZZ9 9ZZ"}) == ["ZZ9 9ZZ"]


@pytest.mark.skipif(not CERTS, reason="no local EPC data")
def test_no_committed_file_contains_an_epc_address():
    addrs, postcodes = epc_identifiers()
    assert len(addrs) > 100 and postcodes
    leaks = {}
    for f in tracked_files():
        try:
            text = (ROOT / f).read_text()
        except UnicodeDecodeError:
            continue
        if hits := find_epc_addresses(text, addrs, postcodes):
            leaks[f] = len(hits)
    assert not leaks, f"EPC addresses/postcodes found in tracked files (file: count): {leaks}"
