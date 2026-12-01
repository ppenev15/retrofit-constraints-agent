"""Fetch domestic EPCs for the study streets from the MHCLG EPC API.

API: https://api.get-energy-performance-data.communities.gov.uk
  GET /api/domestic/search?address=..&council[]=Oxford&page_size=..&current_page=..
  GET /api/certificate?certificate_number=..
Auth: "Authorization: Bearer <EPC_BEARER_TOKEN>" from .env (never printed, never logged).
Rate limit per docs: 6000 requests / 5 min; on 429 back off.

Output (gitignored, NEVER committed - EPC rows contain address = personal data):
  data/epc/search/<street>.json   search hits
  data/epc/certs/<cert>.json      full certificate JSON, latest per UPRN only
Only UPRNs that fall inside the study bbox (OS Open UPRN extract) are kept.
"""
from __future__ import annotations

import csv
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from retrofit_agent.config import EPC_DIR, EXTRACT, STUDY_STREETS, secret

BASE = "https://api.get-energy-performance-data.communities.gov.uk"


def client() -> httpx.Client:
    tok = secret("EPC_BEARER_TOKEN")
    if not tok:
        raise SystemExit("EPC_BEARER_TOKEN missing from .env")
    return httpx.Client(base_url=BASE, timeout=60,
                        headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})


def get(c: httpx.Client, path: str, params: dict) -> httpx.Response:
    for attempt in range(6):
        r = c.get(path, params=params)
        if r.status_code == 429:
            time.sleep(5 * (attempt + 1))
            continue
        return r
    r.raise_for_status()
    return r


def search_street(c: httpx.Client, street: str) -> list[dict]:
    rows, page = [], 1
    while True:
        r = get(c, "/api/domestic/search",
                {"address": street.lower(), "council[]": "Oxford", "page_size": 5000, "current_page": page})
        if r.status_code == 404:
            return rows
        r.raise_for_status()
        d = r.json()
        rows += d["data"]
        if not d["pagination"].get("nextPage"):
            return rows
        page += 1


def on_street(row: dict, street: str) -> bool:
    addr = " ".join(filter(None, [row.get(f"addressLine{i}") for i in range(1, 5)])).upper()
    return re.search(rf"\b{re.escape(street)}\b", addr) is not None


def main() -> None:
    in_bbox = {int(r["UPRN"]) for r in csv.DictReader(open(EXTRACT / "os_uprn.csv"))}
    (EPC_DIR / "search").mkdir(parents=True, exist_ok=True)
    (EPC_DIR / "certs").mkdir(parents=True, exist_ok=True)
    latest: dict[int, dict] = {}
    with client() as c:
        for street in STUDY_STREETS:
            rows = [r for r in search_street(c, street) if on_street(r, street)]
            (EPC_DIR / "search" / f"{street.replace(' ', '_').lower()}.json").write_text(json.dumps(rows))
            kept = 0
            for r in rows:
                u = r.get("uprn")
                if not u or int(u) not in in_bbox:
                    continue
                kept += 1
                prev = latest.get(int(u))
                if prev is None or r["registrationDate"] > prev["registrationDate"]:
                    latest[int(u)] = r
            print(f"{street}: {len(rows)} certificates on street, {kept} with UPRN in study bbox")

        todo = [r["certificateNumber"] for r in latest.values()
                if not (EPC_DIR / "certs" / f"{r['certificateNumber']}.json").exists()]

        def fetch(cn: str) -> int:
            r = get(c, "/api/certificate", {"certificate_number": cn})
            if r.status_code == 200:
                (EPC_DIR / "certs" / f"{cn}.json").write_text(r.text)
            return r.status_code

        with ThreadPoolExecutor(max_workers=4) as ex:
            codes = list(ex.map(fetch, todo))
    print(f"UPRNs with an EPC: {len(latest)}; fetched {codes.count(200)} new certificates, "
          f"{len(codes) - codes.count(200)} failed")


if __name__ == "__main__":
    main()
