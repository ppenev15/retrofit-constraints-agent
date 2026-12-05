"""Audit the listed-building matcher for labelling.

Part 1: every home match (UPRN, NHLE entry, method, parsed range, matched house number).
Part 2: every NHLE entry in the study bbox that matched no home, with its parsed range (or why it has
        none) and the distance to the nearest home on the parsed street / any home.
Part 3: the Oxford City Council outline-UPRN matcher against the other two: homes only it finds, homes
        only the others find, and outline UPRNs near the study that are not EPC homes. Also every home
        whose UPRN point is inside an outline polygon but whose UPRN is not that outline's (e.g. a flat
        with its own UPRN in a listed building).
UPRNs only - no EPC addresses. Writes data/reports/listed_match_report.md (gitignored) and prints it.
"""
from __future__ import annotations

import psycopg

from retrofit_agent.config import DATA, DATABASE_URL, STUDY_STREETS
from retrofit_agent.listed_match import parse_entry_addresses


def fmt_range(nums: set[str]) -> str:
    plain = sorted(int(n) for n in nums if n.isdigit())
    other = sorted(n for n in nums if not n.isdigit())
    if plain and plain == list(range(plain[0], plain[-1] + 1)) and len(plain) > 2:
        parts = [f"{plain[0]}-{plain[-1]}"]
    else:
        parts = [str(n) for n in plain]
    return ", ".join(parts + other)


def fmt_groups(groups) -> tuple[str, str]:
    return ("; ".join(fmt_range(n) for n, _ in groups) or "-", "; ".join(s for _, s in groups) or "-")


def part3(c, lines: list[str]) -> None:
    by_outline = c.execute("""
        SELECT DISTINCT o.list_entry, h.uprn FROM src.listed_building_outline o JOIN src.home h USING (uprn)
        ORDER BY 1, 2""").fetchall()
    by_others = c.execute("""
        SELECT DISTINCT list_entry, uprn FROM src.listed_home_match WHERE method <> 'outline_uprn'
        ORDER BY 1, 2""").fetchall()
    only_outline = sorted(set(by_outline) - set(by_others))
    only_others = sorted(set(by_others) - set(by_outline))
    n_outlines, n_with_uprn = c.execute(
        "SELECT count(*), count(uprn) FROM src.listed_building_outline").fetchone()
    lines.append("\n## Outline-UPRN matcher (Oxford City Council listed-building-outline)\n")
    lines.append(f"Outlines in the study bbox: {n_outlines} ({n_with_uprn} with a UPRN). "
                 f"Home matches by outline UPRN: {len(by_outline)}; by the name/polygon matchers: {len(by_others)}; "
                 f"both: {len(set(by_outline) & set(by_others))}.\n")
    lines.append(f"- found only by the outline UPRN: {only_outline or 'none'}")
    lines.append(f"- found only by the name/polygon matchers: {only_others or 'none'}")
    missing = c.execute("""
        SELECT DISTINCT o.list_entry FROM src.listed_building_outline o JOIN src.home h USING (uprn)
        WHERE o.list_entry NOT IN (SELECT list_entry FROM src.listed_building) ORDER BY 1""").fetchall()
    lines.append(f"- outline UPRN on a home but NHLE entry not loaded (not matched): {[r[0] for r in missing] or 'none'}")
    inside = c.execute("""
        SELECT DISTINCT o.list_entry, h.uprn FROM src.listed_building_outline o JOIN src.home h
          ON ST_Covers(o.geom, h.geom) AND h.uprn IS DISTINCT FROM o.uprn
        WHERE (o.list_entry, h.uprn) NOT IN (SELECT list_entry, uprn FROM src.listed_home_match)
        ORDER BY 1, 2""").fetchall()
    lines.append(f"- home UPRN point inside an outline but not matched (check by hand): {inside or 'none'}")
    lines.append("\nUnmatched NHLE entries within 30 m of a study home, by outline UPRN:\n")
    lines.append("| NHLE | outline UPRN | UPRN in OS Open UPRN | EPC home | nearest study home (m) |")
    lines.append("|---|---|---|---|---|")
    for entry, uprn, in_os, is_home, dist in c.execute("""
            SELECT o.list_entry, o.uprn,
                   EXISTS (SELECT 1 FROM src.os_uprn u WHERE u.uprn = o.uprn),
                   EXISTS (SELECT 1 FROM src.home h WHERE h.uprn = o.uprn),
                   round(min(ST_Distance(o.geom, h.geom))::numeric, 1)
            FROM src.listed_building_outline o, src.home h
            WHERE o.list_entry NOT IN (SELECT list_entry FROM src.listed_home_match)
              AND ST_DWithin(o.geom, h.geom, 30)
            GROUP BY o.list_entry, o.uprn ORDER BY 1, 2""").fetchall():
        lines.append(f"| {entry} | {uprn or '-'} | {'yes' if in_os else 'no'} | {'yes' if is_home else 'no'} | {dist} |")


def main() -> None:
    lines: list[str] = []
    with psycopg.connect(DATABASE_URL) as c:
        matches = c.execute("""
            SELECT m.list_entry, l.name, l.grade, m.method, m.uprn, m.house_no
            FROM src.listed_home_match m JOIN src.listed_building l USING (list_entry)
            ORDER BY m.list_entry, m.uprn""").fetchall()
        lines.append(f"## Matched homes ({len(matches)})\n")
        lines.append("| NHLE | entry name | grade | method | parsed range | UPRN | house no. |")
        lines.append("|---|---|---|---|---|---|---|")
        for entry, name, grade, method, uprn, house_no in matches:
            rng, _ = fmt_groups(parse_entry_addresses(name))
            lines.append(f"| {entry} | {name} | {grade} | {method} | {rng} | {uprn} | {house_no or '-'} |")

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
            groups = parse_entry_addresses(name)
            rng, street = fmt_groups(groups)
            study = [s for _, s in groups if s in STUDY_STREETS]
            if not groups:
                why = "name is not an address"
            elif not study:
                why = "street not in study streets"
            else:
                n_on_street = c.execute(
                    "SELECT count(*) FROM src.home h, src.listed_building l WHERE l.list_entry = %s "
                    "AND h.street = ANY(%s) AND ST_DWithin(h.geom, l.geom_point, 80)", (entry, study)).fetchone()[0]
                why = ("no EPC home with a number in range within 80 m" if n_on_street
                       else "no EPC home on this street within 80 m")
            lines.append(f"| {entry} | {name} | {grade} | {rng} | {street} | {why} | {nearest} |")

        part3(c, lines)

    text = "\n".join(lines) + "\n"
    out = DATA / "reports" / "listed_match_report.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text)
    print(text)


if __name__ == "__main__":
    main()
