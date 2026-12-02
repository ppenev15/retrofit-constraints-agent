# retrofit-constraints-agent

An LLM tool-use agent that answers, for homes on six streets in Jericho and Osney Town (Oxford):

- **which retrofit measures suit the home**: air source heat pump, rooftop solar PV, wall insulation
- **which planning constraints apply**: conservation area, Article 4 direction, listed building, flood zone

**Every claim cites a source record id**, such as `[CA:44015795]`, `[NHLE:1047101]` or
`[FZ:Flood_Zones_2_3_Rivers_and_Sea.116654]`. The model returns its answer as structured claims
(`{"section", "text", "ids"}`, a strict JSON schema). Code then checks every claim, with no LLM involved:
- Each id must have been returned by a tool in this run. Unknown ids are stripped.
- A claim that mentions a constraint must cite a record of that kind.
- A claim left with no valid id is dropped and listed as **unsupported**.

Code renders the kept claims as text. The sentence-level grounding checker
(`src/retrofit_agent/grounding.py`) runs on the rendered text as a second line of defence. A "not found"
result cites the dataset that was checked (`DS:<dataset>@<date>`).

## Architecture

```
question ─► (local) address → UPRN ─► small model: extract ─► small model: tool loop ─► large model: claims (JSON)
                                                                   │                          │
                              tools (pure Python + PostGIS, no LLM)│     code: validate ids, drop unsupported,
                              search_homes · get_home_profile ·    │     render text, grounding check (2nd line)
                              get_planning_constraints · assess_heat_pump ·
                              assess_solar_pv (PVGIS, 100 m cell) · assess_wall_insulation
```

- `src/retrofit_agent/llm.py` is the only provider-specific module (OpenRouter today). It handles:
  - model routing: `extract` and `loop` → small (`anthropic/claude-haiku-5.5`), `answer` → large
    (`anthropic/claude-sonnet-5.5`)
  - an on-disk result cache
  - Anthropic prompt caching: on the system prompt and the latest message in the tool loop, and on the
    system prompt only for the one-off final answer. Measured on 3 homes: the small model's loop reads
    ~1.2–1.3k cached tokens per step. OpenRouter routed the final calls across providers (Google, Azure),
    and only 1 of 6 has read the cached system prompt, so there caching costs ~$0.0005 per call more than
    it saves unless the provider is pinned.
  - parallel area runs
  - logging to `logs/llm_usage.jsonl`: tokens, cache-read and cache-write tokens, the OpenRouter generation id,
    and cost. Cost is OpenRouter's own per-request `usage.cost`, never a local price table.

  It makes no call unless `OPENROUTER_API_KEY` is set, and `RETROFIT_ALLOW_LLM=0` is a hard kill switch.
  OpenRouter's key counter (`GET /api/v1/key`) lags behind the per-request costs by a few minutes. Use
  the log, or `GET /api/v1/generation?id=…`, to reconcile.
- Tool output sent to the model is trimmed to `result` + `facts` (ids included). Citation metadata stays
  local, and no address or postcode is ever sent (`src/retrofit_agent/privacy.py`).
- `src/retrofit_agent/rules.py` holds short summaries of the planning rules (GPDO Parts 1 and 14, Article 4,
  listed building consent) and the heuristics used, each with a link. Answers cite them as `RULE:<id>`.
  They are not legal advice.
- All geometry is stored in EPSG:27700.

## Run

```bash
cp .env.example .env              # EPC_BEARER_TOKEN, OPENROUTER_API_KEY
make up                           # PostGIS container retrofit-db on 127.0.0.1:5433
make data                         # download → extract → fetch constraints + EPC → load
make test                         # unit + tool tests (no LLM)
make tools                        # every tool on 3 example homes (no LLM)
make demo | make eval | make bench
```

## Public material: UPRNs or aggregates only

EPC addresses (and postcodes) are restricted address data and personal data. Committed files,
examples, screenshots and write-ups must never pair an address with EPC data or a verdict:

- `make tools` / `make demo` print `<UPRN n>` in place of addresses (`--show-addresses` is for local use only).
- `tests/test_no_epc_addresses.py` fails if any tracked or staged file contains a house number + street
  taken from the local EPC data.
- EPC-derived figures are published only as street-level aggregates (`reports/epc_aggregates.csv`).

## Verdict rules worth knowing

- **Listed buildings**: wall insulation, *including internal*, is flagged as needing listed building
  consent where it affects the building's character, citing the NHLE entry.
- **Article 4 scope**: every Article 4 direction appears in the constraint lookup, but only those that
  remove Part 1 (house/roof alterations) or Part 14 (renewables) rights feed retrofit verdicts. Oxford's
  city-wide HMO direction (Part 3 Class L, change of use) is reported and excluded (`RULE:ART4-SCOPE`).

## Known limitations

- **Listed buildings**: most NHLE polygons are ~3 m² markers, and one entry often covers a terrace
  (e.g. "4-15, WALTON STREET"). Homes are matched either by point-in-polygon (for real outlines) or by
  house-number range on the same street within 80 m of the NHLE point. The method is shown with every
  match. Entries whose names aren't addresses (churches, schools) only show as "nearby".
  `make listed-report` lists every match and every unmatched entry with its parsed range, for auditing.
- **Roof area**: OS Open Map Local merges terraces into one footprint, so roof share = footprint ÷ OS UPRNs
  in it (capped at half the EPC floor area for houses). Roof orientation is unknown, so PVGIS is run for
  south and east planes.
- **PVGIS gets a 100 m grid cell, not the home**: each home is snapped to the centre of its 100 m British
  National Grid cell, and PVGIS is asked for 1 kWp there (output scales linearly with kWp). One cached
  result per cell and aspect serves every home in the cell. Effect on yield: for 20 cached
  exact-coordinate results (10 homes, south and east), the cell-centre yield was identical to 0.1
  kWh/kWp (0.00% difference; points moved 19–58 m). PVGIS radiation data is far coarser than 100 m;
  its terrain horizon is now taken at the cell centre, which made no measurable difference on flat
  ground here. Shading from nearby buildings is not modelled either way.
- **Article 4 codes** come from planning.data.gov.uk's mapping of older directions (1993, 2011) onto
  current GPDO classes.
- Only homes with an EPC are in scope (addresses come from EPC records).

Data sources and licences: see [DATA_LICENCES.md](DATA_LICENCES.md).
