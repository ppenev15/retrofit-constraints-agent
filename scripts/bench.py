"""make bench: tool latency (always) + LLM latency/tokens/cost per question and for a parallel area run."""
import statistics
import time

from _common import address_of, have_llm

from retrofit_agent import tools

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

from retrofit_agent import llm  # noqa: E402
from retrofit_agent.agent import answer, run_area  # noqa: E402

print("\n== single questions (cache disabled for timing would cost money; cache hits are reported)")
for u in SAMPLE:
    t = time.perf_counter()
    r = answer(f"What retrofit options and planning constraints apply to {address_of(u)}?")
    print(f"  {u}: {time.perf_counter() - t:6.1f}s  {r.usage}")

print("\n== area run: East Street (parallel)")
t = time.perf_counter()
runs = run_area("East Street", max_workers=6)
errs = [r for r in runs if isinstance(r, Exception)]
print(f"  {len(runs)} homes in {time.perf_counter() - t:.1f}s, {len(errs)} errors")
print("  total usage:", llm.usage_summary())
