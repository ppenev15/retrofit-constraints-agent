"""Audit the listed-building matcher for labelling.

Part 1: every home match (UPRN, NHLE entry, method, parsed range, matched house number).
Part 2: every NHLE entry in the study bbox that matched no home, with its parsed range (or why it has
        none) and the distance to the nearest home on the parsed street / any home.
UPRNs only - no EPC addresses. Writes data/reports/listed_match_report.md (gitignored) and prints it.
"""
from __future__ import annotations

import re

import psycopg

from retrofit_agent.config import DATA, DATABASE_URL, STUDY_STREETS
from retrofit_agent.listed_match import parse_entry_numbers


def fmt_range(nums: set[str]) -> str:
    plain = sorted(int(n) for n in nums if n.isdigit())
    other = sorted(n for n in nums if not n.isdigit())
    if plain and plain == list(range(plain[0], plain[-1] + 1)) and len(plain) > 2:
        parts = [f"{plain[0]}-{plain[-1]}"]
    else:
        parts = [str(n) for n in plain]
    return ", ".join(parts + other)


def main() -> None:
    lines: list[str] = []
    with psycopg.connect(DATABASE_URL) as c:
        matches = c.execute("""
            SELECT m.list_entry, l.name, l.grade, m.method, m.uprn, m.detail
            FROM src.listed_home_match m JOIN src.listed_building l USING (list_entry)
            ORDER BY m.list_entry, m.uprn""").fetchall()
        lines.append(f"## Matched homes ({len(matches)})\n")
        lines.append("| NHLE | entry name | grade | method | parsed range | UPRN | house no. |")
        lines.append("|---|---|---|---|---|---|---|")
        for entry, name, grade, method, uprn, detail in matches:
            parsed = parse_entry_numbers(name)
            hn = re.search(r"house number (\S+)", detail or "")
            lines.append(f"| {entry} | {name} | {grade} | {method} | "
                         f"{fmt_range(parsed[0]) if parsed else '-'} | {uprn} | {hn.group(1) if hn else '-'} |")

        rows = c.execute("""
            SELECT l.list_entry, l.name, l.grade,
                   (SELECT round(min(ST_Distance(h.geom, l.geom_point))::numeric, 0) FROM src.home h) AS nearest_home_m
            FROM src.listed_building l
            WHERE l.list_entry NOT IN (SELECT list_entry FROM src.listed_home_match)
            ORDER BY l.list_entry""").fetchall()
        lines.append(f"\n## NHLE entries with no matched home ({len(rows)})\n")
        lines.append("| NHLE | entry name | grade | parsed range | parsed street | why no match | nearest study home (m) |")
        lines.append("|---|---|---|---|---|---|---|")
        for entry, name, grade, nearest in rows:
            parsed = parse_entry_numbers(name)
            if not parsed:
                rng, street, why = "-", "-", "name is not an address"
            else:
                nums, street = parsed
                rng = fmt_range(nums)
                if street not in STUDY_STREETS:
                    why = "street not in study streets"
                else:
                    n_on_street = c.execute(
                        "SELECT count(*) FROM src.home h, src.listed_building l WHERE l.list_entry = %s "
                        "AND h.street = %s AND ST_DWithin(h.geom, l.geom_point, 80)", (entry, street)).fetchone()[0]
                    why = ("no EPC home with a number in range within 80 m" if n_on_street
                           else "no EPC home on this street within 80 m")
            lines.append(f"| {entry} | {name} | {grade} | {rng} | {street} | {why} | {nearest} |")

    text = "\n".join(lines) + "\n"
    out = DATA / "reports" / "listed_match_report.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
