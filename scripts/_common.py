"""Shared helpers for the run scripts.

Output is redacted by default: EPC addresses are replaced by "<UPRN n>" so that demo output, screenshots
and write-ups never pair an address with EPC data or a verdict. Pass --show-addresses for private local use.
"""
import re
import sys

from retrofit_agent import privacy
from retrofit_agent.config import secret

SHOW_ADDRESSES = "--show-addresses" in sys.argv
if SHOW_ADDRESSES:
    sys.argv.remove("--show-addresses")


def have_llm() -> bool:
    return secret("OPENROUTER_API_KEY") is not None


def redact(text: str) -> str:
    """Default output: every known EPC address -> "<UPRN n>", any EPC postcode -> "<postcode>"."""
    if SHOW_ADDRESSES:
        return text
    return re.sub(r"(?<![<\w])UPRN (\d+(?: / UPRN \d+)*)", r"<UPRN \1>", privacy.pseudonymize(text))


def display(text: str) -> str:
    """Agent text (UPRNs only) for the terminal: addresses filled in locally only with --show-addresses."""
    return privacy.localize(text) if SHOW_ADDRESSES else redact(text)
