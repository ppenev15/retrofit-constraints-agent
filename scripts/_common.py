"""Shared helpers for the run scripts.

Output is redacted by default: EPC addresses are replaced by "<UPRN n>" so that demo output, screenshots
and write-ups never pair an address with EPC data or a verdict. Pass --show-addresses for private local use.
"""
import re
import sys

import psycopg

from retrofit_agent.config import DATABASE_URL, secret

SHOW_ADDRESSES = "--show-addresses" in sys.argv
if SHOW_ADDRESSES:
    sys.argv.remove("--show-addresses")


def have_llm() -> bool:
    return secret("OPENROUTER_API_KEY") is not None


def address_of(uprn: int) -> str:
    with psycopg.connect(DATABASE_URL) as c:
        row = c.execute("SELECT address FROM src.home WHERE uprn = %s", (uprn,)).fetchone()
    return f"{row[0]}, Oxford" if row else f"UPRN {uprn}"


_ADDR: list[tuple[re.Pattern, str]] | None = None


def redact(text: str) -> str:
    """Replace every known EPC address with its UPRN, and any remaining EPC postcode with <postcode>."""
    global _ADDR
    if SHOW_ADDRESSES:
        return text
    if _ADDR is None:
        with psycopg.connect(DATABASE_URL) as c:
            rows = c.execute("SELECT uprn, address, postcode FROM src.home").fetchall()
        rows.sort(key=lambda r: -len(r[1]))  # longest first: 'Flat 2, 98 X' before '98 X'
        _ADDR = [(re.compile(re.escape(a) + rf"(,?\s*(Oxford)?,?\s*{re.escape(pc or '')})?", re.I), f"<UPRN {u}>")
                 for u, a, pc in rows]
        _ADDR += [(re.compile(rf"\b{re.escape(pc)}\b", re.I), "<postcode>") for pc in {r[2] for r in rows if r[2]}]
    for pat, repl in _ADDR:
        text = pat.sub(repl, text)
    return text
