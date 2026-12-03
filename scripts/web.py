"""make web: local map at http://127.0.0.1:8765 (loopback only; there is no --host option).

  --budget USD       LLM spend cap for this server process. Without it "Ask the AI" is refused.
  --port N           default 8765
  --show-addresses   show EPC addresses in the UI (private local use only; default: UPRNs)
"""
import argparse

from _common import SHOW_ADDRESSES

from retrofit_agent.web.app import Settings, serve

ap = argparse.ArgumentParser()
ap.add_argument("--budget", type=float, default=None)
ap.add_argument("--port", type=int, default=8765)
a = ap.parse_args()
if a.budget is not None and not 0 < a.budget <= 3:
    raise SystemExit("--budget must be between 0 and 3 USD")
print(f"Map: http://127.0.0.1:{a.port}/  (LLM budget: {'$' + str(a.budget) if a.budget else 'none, Ask the AI off'}; "
      f"addresses {'shown' if SHOW_ADDRESSES else 'hidden'})")
serve(Settings(budget_usd=a.budget, port=a.port, show_addresses=SHOW_ADDRESSES))
