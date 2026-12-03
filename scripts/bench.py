"""make bench: tool latency (always), then the East Street area run two ways (needs a key).

  A  default      final (large-model) call: no prompt cache, OpenRouter picks the provider
  B  pinned+cache final call pinned to one provider (--pin, default "anthropic") with the system
                  prompt cached; the first home runs alone to write the cache, the rest in parallel

Real calls only: the local result cache is bypassed (RETROFIT_LLM_CACHE=0) so A and B are comparable.
Options: --limit N (homes per mode, default all), --budget USD (default 0.40, both modes together),
         --pin SLUG, --mode a|b|both.
"""
import argparse
import json
import os
import statistics
import time

from _common import have_llm

from retrofit_agent import tools

ap = argparse.ArgumentParser()
ap.add_argument("--limit", type=int, default=None)
ap.add_argument("--budget", type=float, default=0.40)
ap.add_argument("--pin", default="anthropic")
ap.add_argument("--mode", choices=["a", "b", "both"], default="both")
ap.add_argument("--street", default="East Street")
args = ap.parse_args()

SAMPLE = [100120810558, 100120816370, 100120841598]
print("== tools (no LLM)")
for name in ("get_planning_constraints", "get_home_profile", "assess_heat_pump", "assess_solar_pv",
             "assess_wall_insulation"):
    ts = []
    for u in SAMPLE * 3:
        t = time.perf_counter()
        tools.TOOLS[name](uprn=u)
        ts.append((time.perf_counter() - t) * 1000)
    print(f"  {name:28s} median {statistics.median(ts):7.1f} ms   max {max(ts):7.1f} ms")

if not have_llm():
    print("\nOPENROUTER_API_KEY not set - skipping LLM benchmark (no LLM calls made).")
    raise SystemExit

os.environ["RETROFIT_LLM_CACHE"] = "0"
from retrofit_agent import llm  # noqa: E402
from retrofit_agent.agent import run_area  # noqa: E402

llm.set_budget(args.budget)
modes = {"a": ("A default (no cache, any provider)", {}),
         "b": (f"B pinned {args.pin} + cached system prompt", {"final_provider": args.pin, "final_cache": True})}
summary = {}
for key in (["a", "b"] if args.mode == "both" else [args.mode]):
    label, kw = modes[key]
    start = sum(1 for _ in open(llm.USAGE_LOG)) if llm.USAGE_LOG.exists() else 0
    t = time.perf_counter()
    runs = run_area(args.street, limit=args.limit, max_workers=6, **kw)
    wall = time.perf_counter() - t
    rows = [json.loads(line) for line in list(open(llm.USAGE_LOG))[start:]]
    ok = [r for r in runs if not isinstance(r, Exception)]
    fin = [r for r in rows if r["role"] == "answer"]
    s = {
        "homes": len(runs), "errors": len(runs) - len(ok), "wall_s": round(wall, 1),
        "cost_total": round(sum(r["cost_usd"] or 0 for r in rows), 5),
        "cost_final": round(sum(r["cost_usd"] or 0 for r in fin), 5),
        "final_cache_read": sum(r["cache_read_tokens"] for r in fin),
        "final_cache_write": sum(r["cache_write_tokens"] for r in fin),
        "final_reads_hit": sum(1 for r in fin if r["cache_read_tokens"]),
        "final_providers": sorted({r.get("upstream") or "?" for r in fin}),
        "claims_kept": sum(len(r.claims) for r in ok), "unsupported": sum(len(r.unsupported) for r in ok),
        "checker_issues": sum(len(r.grounding_issues) for r in ok),
    }
    s["cost_per_home"] = round(s["cost_total"] / max(len(ok), 1), 5)
    summary[key] = s
    print(f"\n== {label}: {args.street}, {len(runs)} homes")
    print("  " + json.dumps(s))
    for r in runs:
        if isinstance(r, Exception):
            print("  error:", type(r).__name__, str(r)[:200])
print("\nspend this bench (usage.cost):", round(sum(v["cost_total"] for v in summary.values()), 5))
