"""Keep EPC addresses and postcodes on this machine.

Owner rule: questions and tool results go to the LLM by UPRN only. No address or postcode ever leaves
this machine; addresses are filled in locally for display only.

- `pseudonymize(text)`  replaces every known EPC address with "UPRN <n>" and every EPC postcode with
                        "<postcode>" (used on the user's question before it is sent).
- `for_llm(tool_out)`   the tool output as the LLM sees it: result + facts only (no citation metadata), no
                        address/postcode fields, no "Address:" fact, then pseudonymized as a final pass.
- `alias_certs(text)`   every real EPC certificate number -> "local-<hash>" (an HMAC under a random local
                        key, data/epc_alias.key). A certificate number is a public key to the address
                        (GOV.UK "Find an energy certificate"), so it never goes to the LLM either.
- `unalias(text)`       local only: "local-<hash>" -> the real certificate number (claim ids for display).
- `find_leaks(obj)`     every EPC address/postcode/certificate number found in any string inside obj (JSON
                        strings are parsed and searched too). llm.complete refuses to send a request with any hit.
- `localize(text)`      local display only: "UPRN <n>" -> "<address> (UPRN <n>)".

Address matching uses "core" forms per home: the address without its flat prefix, house number +
street ("7 example street"), and for named blocks ("3 Sample Court, Example Street")
"<number> <building>". Matching ignores case and commas, and skips numbers that are the end of a range
("4-15 example street", as in NHLE entry names).
"""
from __future__ import annotations

import copy
import functools
import hashlib
import hmac
import json
import os
import re
import secrets
from dataclasses import dataclass

import psycopg

from retrofit_agent.config import DATA, DATABASE_URL
from retrofit_agent.listed_match import house_number

_FLAT = re.compile(r"^(?:(?:basement|ground|first|second|third|top|garden|upper|lower)\s+(?:floor\s+)?)?"
                   r"(?:flat|apartment|maisonette)\b\s*[\w]*\s*,?\s*", re.I)


def norm(text: str) -> str:
    return re.sub(r"[\s,]+", " ", text).strip().lower()


def core_addresses(address: str, street: str) -> set[str]:
    """Normalized forms of one EPC address that would identify it in free text."""
    a = re.sub(r",?\s*oxford\s*$", "", address.strip(), flags=re.I)
    a = norm(_FLAT.sub("", a))   # e.g. '40-42 example street', '3 sample court example street'
    out = {a}
    if hn := house_number(address, street):
        out.add(f"{hn} {street}".lower())
    if m := re.match(r"^(\d+[a-z]?) ((?:[a-z.']+ )*?[a-z.']+ (?:court|place|house|street|road|close|lane|yard))\b", a):
        out.add(f"{m.group(1)} {m.group(2)}")
    return out


@dataclass(frozen=True)
class Identifiers:
    homes: tuple[tuple[int, str, str, str | None], ...]   # (uprn, address, street, postcode)
    cores: frozenset[str]
    postcodes: frozenset[str]
    certs: frozenset[str] = frozenset()                   # real EPC certificate numbers


@functools.cache
def identifiers() -> Identifiers:
    """All EPC addresses/postcodes/certificate numbers in the local DB. Fails (closed) if the DB is
    unreachable."""
    with psycopg.connect(DATABASE_URL) as c:
        rows = c.execute("SELECT uprn, address, street, postcode, certificate_number FROM src.home").fetchall()
    cores = set()
    for _, a, s, _, _ in rows:
        cores |= core_addresses(a, s)
    return Identifiers(tuple(r[:4] for r in rows), frozenset(cores),
                       frozenset(p.upper() for _, _, _, p, _ in rows if p),
                       frozenset(cn for *_, cn in rows if cn))


# --------------------------------------------------------------------------- certificate aliases

ALIAS_KEY = DATA / "epc_alias.key"   # gitignored (data/); random, created once per machine
ALIAS_PREFIX = "local-"
_ALIAS_RE = re.compile(rf"{ALIAS_PREFIX}[0-9a-f]{{16}}")


@functools.cache
def _alias_key() -> bytes:
    if not ALIAS_KEY.exists():
        ALIAS_KEY.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(ALIAS_KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    return bytes.fromhex(ALIAS_KEY.read_text().strip())


def cert_alias(cert: str) -> str:
    """Stable local alias of a certificate number: "local-" + 16 hex of HMAC-SHA256 under the local key.
    Not reversible without the key, so the LLM side cannot look the certificate up."""
    return ALIAS_PREFIX + hmac.new(_alias_key(), cert.encode(), hashlib.sha256).hexdigest()[:16]


@functools.cache
def _alias_map(certs: frozenset[str]) -> dict[str, str]:
    return {cert_alias(c): c for c in certs}


@functools.cache
def _cert_re(certs: frozenset[str]) -> re.Pattern | None:
    """Every certificate number, also with its dashes left out or replaced by spaces."""
    if not certs:
        return None
    alts = "|".join(r"[-\s]?".join(re.escape(p) for p in c.split("-"))
                    for c in sorted(certs, key=len, reverse=True))
    return re.compile(rf"(?<![0-9A-Za-z])(?:{alts})(?![0-9A-Za-z])")


def alias_certs(text: str, ids: Identifiers | None = None) -> str:
    """Every real EPC certificate number in text -> its local alias (so "EPC:<cert>" -> "EPC:local-...")."""
    ids = ids or identifiers()
    pat = _cert_re(ids.certs)
    if pat is None:
        return text
    canon = {re.sub(r"[-\s]", "", c): c for c in ids.certs}
    return pat.sub(lambda m: cert_alias(canon[re.sub(r"[-\s]", "", m.group(0))]), text)


def unalias(text: str, ids: Identifiers | None = None) -> str:
    """Local display only: each "local-<hash>" alias -> the real certificate number. Unknown aliases stay."""
    amap = _alias_map((ids or identifiers()).certs)
    return _ALIAS_RE.sub(lambda m: amap.get(m.group(0), m.group(0)), text)


@functools.cache
def _core_re(cores: frozenset[str]) -> re.Pattern:
    alts = "|".join(re.escape(c) for c in sorted(cores, key=len, reverse=True))
    return re.compile(rf"(?<![\w-])(?:{alts})(?!\w)")


@functools.cache
def _postcode_re(postcodes: frozenset[str]) -> re.Pattern:
    alts = "|".join(re.escape(p).replace(r"\ ", r"\s*") for p in sorted(postcodes))
    return re.compile(rf"(?<![A-Za-z0-9])(?:{alts})(?![A-Za-z0-9])", re.I)


def find_in_text(text: str, cores: frozenset[str], postcodes: frozenset[str] = frozenset()) -> set[str]:
    hits: set[str] = set()
    for line in text.splitlines():  # per line, so a CSV row end + next row's street can't combine
        if cores:
            hits |= set(_core_re(cores).findall(norm(line)))
        if postcodes:
            hits |= {p.upper() for p in _postcode_re(postcodes).findall(line)}
    return hits


def _strings(obj):
    if isinstance(obj, str):
        yield obj
        s = obj.strip()
        if s[:1] in "{[":
            try:
                yield from _strings(json.loads(s))
            except ValueError:
                pass
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _strings(v)


def find_leaks(obj, ids: Identifiers | None = None, certs: bool = True) -> set[str]:
    """EPC core addresses, postcodes and (certs=True) certificate numbers found anywhere in obj (strings,
    dicts, lists, JSON strings). certs=False: for local browser responses in private mode, which show
    real certificate ids by design."""
    ids = ids or identifiers()
    cert_re = _cert_re(ids.certs) if certs else None
    hits: set[str] = set()
    for s in _strings(obj):
        hits |= find_in_text(s, ids.cores, ids.postcodes)
        if cert_re is not None:
            hits |= set(cert_re.findall(s))
    return hits


@functools.cache
def _pseudo_patterns() -> list[tuple[re.Pattern, str, str | None]]:
    """(pattern, replacement, needle), longest address first. `needle` is a literal every match of the
    pattern contains after norm(): the normalized address or core. None for the postcode pattern."""
    ids = identifiers()
    by_core: dict[str, list[int]] = {}
    pats: list[tuple[str, re.Pattern, str, str]] = []
    for u, a, street, pc in ids.homes:
        tail = rf"(?:,?\s*Oxford)?(?:,?\s*{re.escape(pc)})?" if pc else r"(?:,?\s*Oxford)?"
        pats.append((a, re.compile(rf"(?<![\w-]){re.escape(a)}{tail}", re.I), f"UPRN {u}", norm(a)))
        for core in core_addresses(a, street):
            by_core.setdefault(core, []).append(u)
    for core, us in by_core.items():  # e.g. "98 example street" typed for a building of flats
        words = r"[\s,]+".join(re.escape(w) for w in core.split())
        pats.append((core, re.compile(rf"(?<![\w-]){words}(?:,?\s*Oxford)?(?!\w)", re.I),
                     " / ".join(f"UPRN {u}" for u in sorted(us)), core))
    pats.sort(key=lambda p: -len(p[0]))  # longest first: 'Flat 2, 98 X Street' before '98 X Street'
    out: list[tuple[re.Pattern, str, str | None]] = [(p, r, n) for _, p, r, n in pats]
    out.append((_postcode_re(ids.postcodes), "<postcode>", None))
    return out


def _postcode_needles() -> tuple[str, ...]:
    return tuple(sorted(p.replace(" ", "").lower() for p in identifiers().postcodes))


def pseudonymize(text: str) -> str:
    """Every known EPC address -> "UPRN n", every EPC postcode -> "<postcode>".

    Same result as applying every pattern in order, but a pattern runs only when its needle occurs in
    norm() of the current text (a match implies the needle does). The postcode pattern runs only when
    some postcode, spaces removed, occurs in the text with whitespace removed. A typical panel response
    takes about 1 ms instead of about 250 ms for 940 substitutions."""
    n = norm(text)
    for pat, repl, needle in _pseudo_patterns():
        if needle is None:
            squashed = re.sub(r"\s+", "", text).lower()
            if not any(p in squashed for p in _postcode_needles()):
                continue
        elif needle not in n:
            continue
        new = pat.sub(repl, text)
        if new != text:
            text, n = new, norm(new)
    return text


def _drop_address_fields(obj):
    if isinstance(obj, dict):
        return {k: _drop_address_fields(v) for k, v in obj.items() if k not in ("address", "postcode")}
    if isinstance(obj, list):
        return [_drop_address_fields(v) for v in obj]
    return obj


def for_llm(tool_out: dict) -> str:
    """Tool output as sent to the LLM (JSON string): UPRNs, open-data ids and certificate aliases only."""
    out = _drop_address_fields(copy.deepcopy(tool_out))
    # Trim: the model needs the verdict fields and the facts with their ids. Citation metadata (source
    # names, URLs, licences) stays local; it was ~65% of each tool output.
    out = {k: v for k, v in out.items() if k in ("result", "facts", "error")}
    if isinstance(out.get("facts"), list):
        out["facts"] = [f for f in out["facts"] if not str(f.get("claim", "")).startswith("Address:")]
    return alias_certs(pseudonymize(json.dumps(out, default=str)))


def localize(text: str) -> str:
    """Local display only (never for committed files or screenshots): add the address after each UPRN."""
    addr = {u: a for u, a, _, _ in identifiers().homes}
    return re.sub(r"(?<![:\w])UPRN (\d{12})\b",
                  lambda m: f"{addr[int(m.group(1))]} (UPRN {m.group(1)})" if int(m.group(1)) in addr
                  else m.group(0), text)
