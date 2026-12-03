# retrofit-constraints-agent

An LLM tool-use agent that answers, for homes on six streets in Jericho and Osney Town (Oxford):

- **which retrofit measures suit the home**: air source heat pump, rooftop solar PV, wall insulation
- **which planning constraints apply**: conservation area, Article 4 direction, listed building, flood zone

**Every claim cites a source record id**, such as `[CA:44015795]`, `[NHLE:1047101]` or
`[FZ:Flood_Zones_2_3_Rivers_and_Sea.116654]`. The model returns its answer as structured claims
(`{"section": "verdict"|"constraints", "text", "ids"}`, a strict JSON schema), and code appends one fixed
caveat to every answer: "These are rule summaries, not legal advice. Confirm with the local planning
authority before starting work." Code then checks every claim, with no LLM involved:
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
  - Anthropic prompt caching in the small-model tool loop (system prompt + latest message). The final
    call is uncached by default. Area runs can pin one provider and cache its system prompt
    (`make bench`). See [Inference engineering](#inference-engineering).
  - an optional spend cap per process (`RETROFIT_BUDGET_USD`, or `llm.set_budget`)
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
make demo | make eval | make bench   # LLM; RETROFIT_BUDGET_USD caps spend
make eval-labels                  # labelling CSV for the owner (see LABELLING.md)
make eval-import                  # read the labelled CSV back
make web BUDGET=0.20              # local map on http://127.0.0.1:8765 (BUDGET enables "Ask the AI")
```

## Web map (`make web`)

A FastAPI backend (`src/retrofit_agent/web/app.py`) and one MapLibre GL JS page (`src/retrofit_agent/web/static/`, no build
step). It serves on 127.0.0.1 only, and there is no host option.

- **Layers** (GeoJSON from PostGIS): OS buildings, conservation areas, Article 4 areas, listed buildings,
  flood zones 2/3 and UPRN points, with toggles and a legend. The basemap is OpenStreetMap raster tiles.
  With `OS_API_KEY` in `.env`, an OS Maps API basemap (Light_3857, zoom 7–16) is also available. Its
  tiles go through the backend, so the key never reaches the browser.
- **Coordinate transform**: `ST_Transform(geom, 4326)` in PostGIS. The container's PROJ 7.2.1 has no
  OSTN15 grid, so it uses EPSG:1314 *OSGB36 to WGS 84 (6)*, a 7-parameter Helmert transformation
  accurate to about 2 m (OSTN15 is about 0.1 m). A test checks that the output matches EPSG:1314.
- **Buildings coloured by tool verdict** for solar, heat pump or wall insulation. These come from the
  tools only, with no LLM. They are computed once per server start in the background (about 30 s), and
  a building whose homes differ is shown as *mixed*.
- **Click a building, or search by address or UPRN.** The lookup runs on the local DB only and is sent
  by POST, so typed addresses stay out of the access log. The side panel shows constraints and tool facts
  straight away with no LLM, and lists the flats when one OS footprint holds several homes.
- **Ask the AI** runs the agent on a fixed question template with the UPRN. The browser cannot send free
  text to the LLM, and `llm.check_outgoing` still refuses any request with an address. The panel shows
  the claims with their ids, the dropped claims, the fixed caveat, the cost of the answer and the
  session spend. Every id chip is clickable: it highlights the cited feature on the map and shows the
  record's metadata.
- **Guards**: Ask is refused without `BUDGET` (per-process cap, at most $3), runs one at a time, and is
  limited to one answer per 20 s and 15 an hour. POSTs need a same-origin header, and the Host header
  must be `127.0.0.1` or `localhost`, which blocks DNS rebinding.
- **Addresses** are hidden by default: labels are `UPRN n` and every response is pseudonymized.
  `make web SHOW_ADDRESSES=1` shows them, for private local use only. Screenshots of the map pair
  locations with EPC-derived verdicts, so treat them as non-public.

One live answer through the API (`RETROFIT_WEB_LIVE=1 pytest tests/test_web.py -k live`, solar question,
uncached) cost $0.0141: Haiku extract and loop $0.0005, Sonnet answer $0.0136.

## Inference engineering

All figures are measured. Costs are OpenRouter's per-request `usage.cost` from `logs/llm_usage.jsonl`.
Prices are Haiku 5.5 at $0.10 in / $0.50 out and Sonnet 5.5 at $2 in / $10 out per million tokens.
Cache writes cost 1.25× input and cache reads 0.1× input.

### Cost per question (`make demo`, the same 3 homes)

| step | pipeline | solar | heat pump + flood | walls + listed | total | citation result |
|---|---|---|---|---|---|---|
| 0 | Sonnet runs the tool loop, full tool output, free-text answer, regex checker + 1 repair | $0.0562 | $0.0448 | $0.0558 | **$0.157** | 1 of 3 answers failed the checker |
| 1 | Haiku tool loop, trimmed tool output, Sonnet structured claims, caching everywhere | $0.0147 | $0.0127 | $0.0161 | **$0.044** | 24 claims kept, 0 dropped |
| 2 | same, final call caches its system prompt only | $0.0150 | $0.0138 | $0.0154 | **$0.044** | 3 caveat claims dropped (they named a constraint) |
| 3 | final call uncached; code appends a fixed caveat | $0.0135 | $0.0123 | $0.0140 | **$0.040** | 22 claims kept, 0 dropped, checker clean |

How step 0 → 1 cut cost by 73%:
- **Smaller tool output.** Source metadata (names, URLs, licences) stays local. The model gets `result`
  + `facts` with ids: about 24k → 7k characters for all five tools on one home. Prompt tokens per
  question fell from 13.8k–18.5k to 7.0k–7.8k.
- **Small model for the tool loop.** Haiku picked the same tools as Sonnet on all three questions.
  Sonnet now makes one call per question, for the final answer. That call is about 95% of the cost of
  a question, and its output tokens are the largest part.
- **No repair round.** Structured claims are checked by code, and unsupported claims are dropped
  instead of re-asking the model.

### Prompt caching

**Tool loop (Haiku).** Each step reads the cached system prompt, tools and conversation so far
(1.2k–1.3k tokens). On the 3 demo questions: 6,071 tokens written and 7,585 read, saving about $0.0005
in total. The saving is small, but positive. On single questions, these are now the only cache
writes (the final call writes none).

**Final call (Sonnet), single questions.** The shared prefix is the system prompt plus the answer
schema, about 920–950 tokens. One write costs an extra $0.00046, and each read saves $0.00175. A read
needs the same provider within the cache lifetime, but OpenRouter routed the final calls across
**Google, Azure, Anthropic and Claude Platform on AWS**. The cache isn't shared between them (and
two Google calls in a row also missed). Only 1 of 6 final calls read the cache, so caching cost more
than it saved. **It is off by default.**

**Final call, area run** (`make bench`: East Street, the first 8 homes per mode, all real calls):

| mode | homes | final-call cost | total | per home | cache reads | wall time |
|---|---|---|---|---|---|---|
| A: no cache, any provider | 8 | $0.1505 | $0.1556 | $0.0194 | 0 | 23.4 s |
| B: pinned `anthropic` + cached system prompt | 8 | $0.1356 | $0.1376 | $0.0172 | 7 of 7 (6,433 tokens) | 30.7 s |

**Where caching pays:** many final calls with the same system prompt, **on one pinned provider**, within
the cache lifetime. That's an area run, not single questions. The first read pays back the write
(0.26 reads needed to break even), and each further home saves about $0.0017, about 9% of its cost.
For the whole East Street run (26 homes) that's about $0.50 → $0.46. Mode B is slower, because the first home runs
alone to write the cache before the parallel run starts. Pinning also removes fallback: if Anthropic
is down, the run fails instead of rerouting.

### Provider routing and cost accounting

- **Cache reuse depends on routing.** Without a pin, consecutive identical prefixes landed on different
  providers. Caching only helps if the provider is pinned (`provider: {order: [...], allow_fallbacks:
  false}`).
- **The key's spend counter lags.** Right after the first demo, `GET /api/v1/key` showed $0.106
  against a $0.157 sum of `usage.cost`. Minutes later it showed exactly $0.1569281, which matched
  `GET /api/v1/generation` for every request. The same lag happened after later runs. Reconcile with
  the log, which stores each generation id, not with the key counter.
- **Measuring needs real calls.** The local result cache returns earlier responses for free.
  `RETROFIT_LLM_CACHE=0` bypasses it (`make bench` always does).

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
