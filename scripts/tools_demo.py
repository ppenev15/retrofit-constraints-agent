"""Call every tool directly (no LLM) for example homes and print compact results.

Usage: python scripts/tools_demo.py [UPRN ...]   (default: one example home per area type)
Addresses are redacted to UPRNs unless --show-addresses is given (local use only).
"""
from __future__ import annotations

import json
import sys

from _common import redact

from retrofit_agent.tools import TOOLS, search_homes


def show(name: str, out: dict) -> None:
    print(f"\n--- {name}")
    print(redact("result: " + json.dumps(out["result"], default=str)[:600]))
    for f in out["facts"]:
        print(redact(f"  * {f['claim']}  {' '.join('[' + c + ']' for c in f['cite'])}"))


def main(uprns: list[int]) -> None:
    for u in uprns:
        print("=" * 100, f"\nUPRN {u}")
        for name in ("get_home_profile", "get_planning_constraints", "assess_heat_pump",
                     "assess_solar_pv", "assess_wall_insulation"):
            show(name, TOOLS[name](uprn=u))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        main([int(a) for a in sys.argv[1:]])
    else:
        print(redact(json.dumps(search_homes(street="Cardigan Street", limit=3)["result"], indent=1)))
