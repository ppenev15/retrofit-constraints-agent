"""make demo: agent answers for example questions. Without OPENROUTER_API_KEY: tools-only output."""
import subprocess
import sys

from _common import SHOW_ADDRESSES, address_of, have_llm, redact

EXAMPLES = [
    (100120810558, "Can I put solar panels on {address}, and do I need planning permission?"),
    (100120816370, "Is {address} suitable for a heat pump, and is it at flood risk?"),
    (100120841598, "What wall insulation could {address} have? Is it listed?"),
]

if not have_llm():
    print("OPENROUTER_API_KEY not set - running the tools directly instead (no LLM calls).\n")
    flag = ["--show-addresses"] if SHOW_ADDRESSES else []
    sys.exit(subprocess.call([sys.executable, "scripts/tools_demo.py", *[str(u) for u, _ in EXAMPLES], *flag]))

from retrofit_agent.agent import answer  # noqa: E402

for uprn, q in EXAMPLES:
    run = answer(q.format(address=address_of(uprn)))
    print("=" * 100, redact(f"\nQ: {run.question}\n\n{run.answer}\n"))
    print("tools:", [c["name"] for c in run.tool_calls])
    print("grounding issues:", run.grounding_issues or "none")
    print("usage:", run.usage)
