"""make demo: agent answers for example questions. Without OPENROUTER_API_KEY: tools-only output.

Questions go to the LLM by UPRN only; --show-addresses fills addresses in locally for display."""
import subprocess
import sys

from _common import SHOW_ADDRESSES, display, have_llm

EXAMPLES = [
    (100120810558, "Can I put solar panels on {home}, and do I need planning permission?"),
    (100120816370, "Is {home} suitable for a heat pump, and is it at flood risk?"),
    (100120841598, "What wall insulation could {home} have? Is it listed?"),
]

if not have_llm():
    print("OPENROUTER_API_KEY not set - running the tools directly instead (no LLM calls).\n")
    flag = ["--show-addresses"] if SHOW_ADDRESSES else []
    sys.exit(subprocess.call([sys.executable, "scripts/tools_demo.py", *[str(u) for u, _ in EXAMPLES], *flag]))

from retrofit_agent.agent import answer  # noqa: E402

for uprn, q in EXAMPLES:
    run = answer(q.format(home=f"UPRN {uprn}"))
    print("=" * 100, display(f"\nQ: {run.question_sent}\n\n{run.answer}\n"))
    print("tools:", [c["name"] for c in run.tool_calls])
    print(f"claims kept: {len(run.claims)}  unsupported (dropped): {len(run.unsupported)}"
          f"  invalid ids stripped: {run.stripped_ids or 'none'}")
    for u in run.unsupported:
        print(display(f"  UNSUPPORTED [{u['section']}] {u['text']}  ids={u['ids']}  ({u['reason']})"))
    print("second-line checker issues:", run.grounding_issues or "none")
    print("usage:", run.usage)

from retrofit_agent import llm  # noqa: E402

print("=" * 100, "\ntotal:", llm.usage_summary())
