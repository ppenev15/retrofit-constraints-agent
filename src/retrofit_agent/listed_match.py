"""Match NHLE list entries to homes by the house numbers in the entry name (e.g. '96-101, WALTON STREET'),
and parse the UPRN field of Oxford City Council's listed-building outlines."""
from __future__ import annotations

import re

NUM = r"\d+[A-Z]?"


def _parse_group(text: str) -> tuple[set[str], str] | None:
    m = re.match(rf"^\s*(?:NOS?\.?\s*)?((?:{NUM})(?:\s*(?:-|,|AND|TO)\s*{NUM})*)\s*,\s*(.+?)\s*$", text)
    if not m:
        return None
    nums_part, street = m.group(1), m.group(2)
    nums: set[str] = set()
    for chunk in re.split(r"\s*(?:,|AND)\s*", nums_part):
        if re.search(r"-|\bTO\b", chunk):
            a, b = (int(re.match(r"\d+", x.strip()).group()) for x in re.split(r"-|\bTO\b", chunk))
            nums.update(str(i) for i in range(a, b + 1))
        elif chunk:
            nums.add(chunk.strip())
    return nums, street


def parse_entry_addresses(name: str) -> list[tuple[set[str], str]]:
    """Every (house numbers, street) group in an NHLE entry name; [] when the name is not an address.
    '4-15, WALTON STREET' -> [({'4',...,'15'}, 'WALTON STREET')]
    '1, 1A AND 2, WALTON STREET' -> [({'1','1A','2'}, 'WALTON STREET')]
    'NOS. 2 TO 63, ST JOHN STREET AND 5, PUSEY STREET' -> [({'2',...,'63'}, 'ST JOHN STREET'), ({'5'}, 'PUSEY STREET')]
    Every part must parse, so 'CHURCH OF ST BARNABAS' or a description with a number gives []."""
    parts = re.split(r"(?<=[A-Z]{2})\s+AND\s+(?=(?:NOS?\.?\s*)?\d)", name.upper())
    groups = [_parse_group(p) for p in parts]
    return groups if groups and all(groups) else []


def parse_entry_numbers(name: str) -> tuple[set[str], str] | None:
    """The first group of parse_entry_addresses, or None."""
    groups = parse_entry_addresses(name)
    return groups[0] if groups else None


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


def parse_uprns(field: str | None) -> list[int]:
    """UPRNs in a listed-building-outline 'uprns' field. The council's values can carry a leading zero
    or an invisible left-to-right mark: '010013990540' -> [10013990540], '\u200e200004678202' -> [...]."""
    return [int(t) for t in re.findall(r"\d+", field or "") if int(t) > 0]
