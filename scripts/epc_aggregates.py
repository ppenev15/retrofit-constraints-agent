"""Street-level EPC aggregates - the ONLY EPC-derived output that may be committed.

No addresses, UPRNs or certificate numbers. Cells with fewer than MIN_CELL homes are suppressed.
Writes reports/epc_aggregates.csv.
"""
from __future__ import annotations

import csv

import psycopg

from retrofit_agent.config import DATABASE_URL, ROOT

MIN_CELL = 5

SQL = """
WITH h AS (
  SELECT e.* FROM src.home h JOIN src.epc_certificate e USING (certificate_number)
)
SELECT street,
       count(*)                                                        AS homes_with_epc,
       count(*) FILTER (WHERE band IN ('A','B','C'))                   AS band_a_to_c,
       count(*) FILTER (WHERE band = 'D')                              AS band_d,
       count(*) FILTER (WHERE band IN ('E','F','G'))                   AS band_e_to_g,
       round(avg(rating))                                              AS mean_sap_rating,
       count(*) FILTER (WHERE walls ILIKE '%%solid%%' AND (walls ILIKE '%%no insulation%%' OR walls ILIKE '%%as built%%'))
                                                                       AS solid_wall_uninsulated,
       count(*) FILTER (WHERE walls ILIKE '%%cavity%%' AND walls ILIKE '%%no insulation%%') AS cavity_unfilled,
       count(*) FILTER (WHERE main_heating ILIKE '%%mains gas%%')      AS mains_gas_heating,
       count(*) FILTER (WHERE main_heating ILIKE '%%heat pump%%')      AS heat_pump,
       count(*) FILTER (WHERE dwelling_type ILIKE '%%flat%%' OR dwelling_type ILIKE '%%maisonette%%') AS flats
FROM h GROUP BY street ORDER BY street
"""


def main() -> None:
    with psycopg.connect(DATABASE_URL) as c, c.cursor() as cur:
        cur.execute(SQL)
        cols = [d.name for d in cur.description]
        rows = cur.fetchall()
    out = ROOT / "reports" / "epc_aggregates.csv"
    out.parent.mkdir(exist_ok=True)
    with open(out, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            n = r[1]
            if n < MIN_CELL:
                continue
            w.writerow([r[0], n] + [(v if v is None or not isinstance(v, int) or v >= MIN_CELL or v == 0
                                     else f"<{MIN_CELL}") for v in r[2:]])
    print(out.read_text())


if __name__ == "__main__":
    main()
