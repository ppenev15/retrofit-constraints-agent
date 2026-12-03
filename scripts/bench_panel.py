"""make bench-panel: latency of the web side panel (/api/home) per home. No LLM calls.

Runs the real FastAPI app in-process (TestClient). Each home is requested once to warm the PVGIS cell
cache and the worker thread, then timed. Prints UPRN counts and timings only.
  --n N      homes to time (an even spread over all homes; default 40)
"""
import argparse
import statistics
import time

import psycopg
from fastapi.testclient import TestClient

from retrofit_agent import synthetic
from retrofit_agent.config import DATABASE_URL
from retrofit_agent.web import app as web

ap = argparse.ArgumentParser()
ap.add_argument("--n", type=int, default=40)
a = ap.parse_args()

with psycopg.connect(DATABASE_URL) as c:
    all_uprns = [r[0] for r in c.execute("SELECT uprn FROM src.home ORDER BY uprn")]
uprns = all_uprns[:: max(1, len(all_uprns) // a.n)][: a.n]
client = TestClient(web.create_app(web.Settings(precompute_verdicts=False, llm_enabled=False, os_api_key="")),
                    base_url="http://127.0.0.1:8765")

t0 = time.perf_counter()
client.get(f"/api/home/{uprns[0]}")
first = (time.perf_counter() - t0) * 1000
for u in uprns:
    client.get(f"/api/home/{u}")
ms = []
for u in uprns:
    t = time.perf_counter()
    r = client.get(f"/api/home/{u}")
    ms.append((time.perf_counter() - t) * 1000)
    assert r.status_code == 200, r.status_code
ms.sort()
print(f"EPC data: {'synthetic' if synthetic.enabled() else 'real'}; homes timed: {len(ms)} of {len(all_uprns)}")
print(f"/api/home  median {statistics.median(ms):.0f} ms  p90 {ms[int(0.9 * len(ms)) - 1]:.0f} ms  "
      f"max {ms[-1]:.0f} ms  (first request of the process {first:.0f} ms)")
