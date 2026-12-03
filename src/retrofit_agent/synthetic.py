"""Public demo mode: DEMO_SYNTHETIC_EPC=1 replaces every EPC attribute with synthetic values.

This is the only mode allowed for public screenshots and videos (README "Public demo mode").

- Values are deterministic per UPRN: a seed from sha256("synthetic-epc:<uprn>"). They are drawn from
  fixed vocabularies and never derived from, or correlated with, the home's real certificate.
- The certificate id is "SYNTH-<uprn>" (cited as EPC:SYNTH-<uprn>), with no register URL.
- Addresses and postcodes (EPC fields) are not read: tools return None for them, address search is
  off and SHOW_ADDRESSES is refused.
- Still from real data: which UPRNs are homes (an EPC exists), their street, OS footprints and the
  open-data constraints. The privacy guard (privacy.identifiers) still loads the real address list,
  only to block any address from reaching the LLM or a response.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import os
import random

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


def epc_row(uprn: int) -> dict:
    """A synthetic row with the src.epc_certificate columns the tools read."""
    rng = random.Random(hashlib.sha256(f"synthetic-epc:{int(uprn)}".encode()).digest())
    dwelling = _pick(rng, _DWELLING)
    flat = dwelling in ("Flat", "Maisonette")
    heating = _pick(rng, _HEATING)
    rating = rng.randint(28, 86)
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
        "walls": _pick(rng, _WALLS),
        "roof": _pick(rng, _ROOF_FLAT if flat else _ROOF_HOUSE),
        "floor": rng.choice(_FLOOR[2:] if flat and rng.random() < 0.6 else _FLOOR[:2]),
        "main_heating": heating,
        "hot_water": _HOT_WATER[heating],
        "windows": rng.choice(_WINDOWS),
        "mains_gas": "Y" if "gas" in heating else rng.choice(["Y", "N"]),
    }


def is_synthetic_cert(certificate_number: str) -> bool:
    return certificate_number.startswith(CERT_PREFIX)
