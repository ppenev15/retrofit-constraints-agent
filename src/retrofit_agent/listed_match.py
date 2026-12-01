"""Match NHLE list entries to homes by the house numbers in the entry name (e.g. '96-101, WALTON STREET')."""
from __future__ import annotations

import re

NUM = r"\d+[A-Z]?"


def parse_entry_numbers(name: str) -> tuple[set[str], str] | None:
    """'4-15, WALTON STREET' -> ({'4',...,'15'}, 'WALTON STREET'); '1, 1A AND 2, WALTON STREET' -> ({'1','1A','2'}, ...).
    Returns None when the name is not an address (e.g. 'CHURCH OF ST BARNABAS')."""
    m = re.match(rf"^\s*((?:{NUM})(?:\s*(?:-|,|AND)\s*{NUM})*)\s*,\s*(.+?)\s*$", name.upper())
    if not m:
        return None
    nums_part, street = m.group(1), m.group(2)
    nums: set[str] = set()
    for chunk in re.split(r"\s*(?:,|AND)\s*", nums_part):
        if "-" in chunk:
            a, b = (int(re.match(r"\d+", x).group()) for x in chunk.split("-"))
            nums.update(str(i) for i in range(a, b + 1))
        elif chunk:
            nums.add(chunk.strip())
    return nums, street


def house_number(address: str, street: str) -> str | None:
    """'Flat 2, 98a Walton Street' -> '98A' (the number immediately before the street name)."""
    m = re.search(rf"\b({NUM})\b[\s,]*{re.escape(street)}", address.upper())
    return m.group(1) if m else None


def matches(entry_nums: set[str], house: str) -> bool:
    if house in entry_nums:
        return True
    base = re.match(r"\d+", house).group()
    # '98A' is part of building 98 when the entry lists plain numbers (a range like 96-101)
    return base in entry_nums and base != house and not any(n.startswith(base) and n != base for n in entry_nums)
