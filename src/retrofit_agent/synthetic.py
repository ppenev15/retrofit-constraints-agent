"""Public demo mode: DEMO_SYNTHETIC_EPC=1 replaces every EPC attribute with synthetic values.

This is the only mode allowed for public screenshots and videos (README "Public demo mode").

- Street-level proportions match the published reports/epc_aggregates.csv (the only EPC-derived file
  that may be published): per street, the EPC band group, uninsulated solid / unfilled cavity walls,
  mains gas / heat pump heating and flats are dealt out in exactly the published counts, and SAP
  ratings are drawn within each band and nudged to the published street mean. A suppressed cell
  ("<5") gets a synthetic count of 1-4 (deterministic per street and column), so it stays "<5".
- Which home gets which value is decided by hashing the UPRN (sha256), never by the home's real
  certificate: the inputs are the published CSV and the UPRN -> street list only. Deterministic per
  UPRN for a given set of homes. Other details (age band, windows, floor, roof subtype, floor area)
  are drawn per UPRN from fixed vocabularies.
- The certificate id is "SYNTH-<uprn>" (cited as EPC:SYNTH-<uprn>), with no register URL.
- Addresses and postcodes (EPC fields) are not read: tools return None for them, address search is
  off and SHOW_ADDRESSES is refused.
- Still from real data: which UPRNs are homes (an EPC exists), their street, OS footprints and the
  open-data constraints. The privacy guard (privacy.identifiers) still loads the real address list,
  only to block any address from reaching the LLM or a response.
"""
from __future__ import annotations

import csv
import datetime as dt
import functools
import hashlib
import os
import random

from retrofit_agent.config import ROOT

AGGREGATES = ROOT / "reports" / "epc_aggregates.csv"
SUPPRESSED = "<5"
# (column, category) groups dealt out per street; the remainder of a group is its last category.
GROUPS = {
    "band": [("band_a_to_c", "ac"), ("band_d", "d"), ("band_e_to_g", "eg")],
    "walls": [("solid_wall_uninsulated", "solid_uninsulated"), ("cavity_unfilled", "cavity_unfilled"),
              (None, "other")],
    "heating": [("mains_gas_heating", "gas"), ("heat_pump", "heat_pump"), (None, "other")],
    "flat": [("flats", "flat"), (None, "house")],
}
RATING_RANGE = {"ac": (69, 86), "d": (55, 68), "eg": (28, 54)}

LABEL = "synthetic EPC data"
NOTICE = ("Synthetic EPC data (public demo mode): EPC values are generated per UPRN for demonstration "
          "and are not this home's real certificate.")
CERT_PREFIX = "SYNTH-"

# Descriptions in RdSAP wording, so the assessment tools treat them as they treat real certificates.
_DWELLING = [("Mid-terrace house", 5), ("End-terrace house", 3), ("Semi-detached house", 1),
             ("Flat", 4), ("Maisonette", 1)]
_WALLS = [("Solid brick, as built, no insulation (assumed)", 6), ("Solid brick, with internal insulation", 1),
          ("Cavity wall, as built, no insulation (assumed)", 2), ("Cavity wall, filled cavity", 2),
          ("Timber frame, as built, partial insulation (assumed)", 1)]
_ROOF_HOUSE = [("Pitched, 100 mm loft insulation", 4), ("Pitched, 270 mm loft insulation", 3),
               ("Pitched, no insulation (assumed)", 2), ("Roof room(s), insulated (assumed)", 1)]
_ROOF_FLAT = [("(another dwelling above)", 3), ("Pitched, 200 mm loft insulation", 1)]
_HEATING = [("Boiler and radiators, mains gas", 8), ("Air source heat pump, radiators, electric", 1),
            ("Electric storage heaters", 1), ("Room heaters, electric", 1)]
_HOT_WATER = {"Boiler and radiators, mains gas": "From main system",
              "Air source heat pump, radiators, electric": "From main system",
              "Electric storage heaters": "Electric immersion, off-peak",
              "Room heaters, electric": "Electric immersion, standard tariff"}
_FLOOR = ["Suspended, no insulation (assumed)", "Solid, no insulation (assumed)", "(another dwelling below)"]
_WINDOWS = ["Fully double glazed", "Partial double glazing", "Single glazed"]
_AGE = ["A", "B", "C", "D", "E", "F", "K"]


def enabled() -> bool:
    return os.environ.get("DEMO_SYNTHETIC_EPC", "").strip() == "1"


def _pick(rng: random.Random, weighted: list[tuple[str, int]]) -> str:
    values, weights = zip(*weighted)
    return rng.choices(values, weights=weights)[0]


def _band(rating: int) -> str:
    for floor, band in ((92, "A"), (81, "B"), (69, "C"), (55, "D"), (39, "E"), (21, "F")):
        if rating >= floor:
            return band
    return "G"


def _h(*parts) -> int:
    return int.from_bytes(hashlib.sha256(":".join(map(str, parts)).encode()).digest()[:8], "big")


def _counts(row: dict, street: str, n: int, group: str) -> list[tuple[str, int]]:
    """Exact per-category counts for one street. Suppressed cells -> 1..4 (stay suppressed)."""
    out, used = [], 0
    for col, cat in GROUPS[group]:
        if col is None:
            continue
        v = row[col]
        k = 1 + _h("suppressed", street, col) % 4 if v == SUPPRESSED else int(v)
        out.append((cat, k))
        used += k
    if group == "band":                      # bands partition the street: no remainder category
        out[-1] = (out[-1][0], out[-1][1] + n - used)
    else:
        out.append((GROUPS[group][-1][1], n - used))
    return out


def allocate(homes: list[tuple[int, str]], aggregates: list[dict]) -> dict[int, dict]:
    """uprn -> {band, walls, heating, flat, rating} matching the street aggregates exactly.
    homes: (uprn, street). Pure: no database, no real EPC values."""
    agg = {r["street"]: r for r in aggregates}
    by_street: dict[str, list[int]] = {}
    for u, st in homes:
        by_street.setdefault(st, []).append(int(u))
    out: dict[int, dict] = {}
    for street, uprns in by_street.items():
        row = agg.get(street)
        if row is None or int(row["homes_with_epc"]) != len(uprns):
            continue                        # no published row to match: per-UPRN draw instead
        alloc = {u: {} for u in uprns}
        for group in GROUPS:
            order = sorted(uprns, key=lambda u: _h(group, u))
            i = 0
            for cat, k in _counts(row, street, len(uprns), group):
                for u in order[i:i + k]:
                    alloc[u][group] = cat
                i += k
        # ratings within the band, then shifted (inside the band) towards the published mean
        for u in uprns:
            lo, hi = RATING_RANGE[alloc[u]["band"]]
            alloc[u]["rating"] = lo + _h("rating", u) % (hi - lo + 1)
        target = float(row["mean_sap_rating"])
        for _ in range(40):
            diff = target - sum(a["rating"] for a in alloc.values()) / len(uprns)
            if abs(diff) < 0.5:
                break
            step = 1 if diff > 0 else -1
            for a in alloc.values():
                lo, hi = RATING_RANGE[a["band"]]
                a["rating"] = min(hi, max(lo, a["rating"] + step))
        out.update(alloc)
    return out


def read_aggregates() -> list[dict]:
    with open(AGGREGATES, newline="") as f:
        return list(csv.DictReader(f))


@functools.cache
def _allocation() -> dict[int, dict]:
    from retrofit_agent.db import connect   # uprn + street only: no EPC value, address or postcode
    with connect() as c:
        homes = [(r["uprn"], r["street"]) for r in c.execute("SELECT uprn, street FROM src.home ORDER BY uprn")]
    return allocate(homes, read_aggregates())


_WALL_TEXT = {"solid_uninsulated": ["Solid brick, as built, no insulation (assumed)"],
              "cavity_unfilled": ["Cavity wall, as built, no insulation (assumed)"],
              "other": ["Solid brick, with internal insulation", "Cavity wall, filled cavity",
                        "Timber frame, as built, partial insulation (assumed)"]}
_HEAT_TEXT = {"gas": ["Boiler and radiators, mains gas"], "heat_pump": ["Air source heat pump, radiators, electric"],
              "other": ["Electric storage heaters", "Room heaters, electric"]}


def epc_row(uprn: int) -> dict:
    """A synthetic row with the src.epc_certificate columns the tools read."""
    return draw(uprn, _allocation().get(int(uprn)))


def draw(uprn: int, alloc: dict | None) -> dict:
    """Pure. alloc: this UPRN's street-matched categories (allocate), or None for a free per-UPRN draw."""
    rng = random.Random(hashlib.sha256(f"synthetic-epc:{int(uprn)}".encode()).digest())
    if alloc:
        flat = alloc["flat"] == "flat"
        dwelling = rng.choice(["Flat", "Flat", "Flat", "Maisonette"] if flat else
                              ["Mid-terrace house", "Mid-terrace house", "End-terrace house", "Semi-detached house"])
        heating = rng.choice(_HEAT_TEXT[alloc["heating"]])
        rating = alloc["rating"]
        walls = rng.choice(_WALL_TEXT[alloc["walls"]])
    else:
        dwelling = _pick(rng, _DWELLING)
        flat = dwelling in ("Flat", "Maisonette")
        heating = _pick(rng, _HEATING)
        rating = rng.randint(28, 86)
        walls = _pick(rng, _WALLS)
    return {
        "certificate_number": f"{CERT_PREFIX}{int(uprn)}",
        "uprn": int(uprn),
        "registration_date": dt.date(2015, 1, 1) + dt.timedelta(days=rng.randint(0, 3600)),
        "schema_type": "synthetic",
        "band": _band(rating),
        "rating": rating,
        "dwelling_type": dwelling,
        "floor_area_m2": rng.randint(32, 70) if flat else rng.randint(60, 150),
        "age_band": rng.choice(_AGE),
        "walls": walls,
        "roof": _pick(rng, _ROOF_FLAT if flat else _ROOF_HOUSE),
        "floor": rng.choice(_FLOOR[2:] if flat and rng.random() < 0.6 else _FLOOR[:2]),
        "main_heating": heating,
        "hot_water": _HOT_WATER[heating],
        "windows": rng.choice(_WINDOWS),
        "mains_gas": "Y" if "gas" in heating else rng.choice(["Y", "N"]),
    }


def is_synthetic_cert(certificate_number: str) -> bool:
    return certificate_number.startswith(CERT_PREFIX)
