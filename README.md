# Retrofit Constraints Agent

[![Demo (synthetic EPC data): click to play](docs/media/demo-poster.png)](docs/media/demo.mp4)

*Demo (synthetic EPC data): click to play*

*An LLM agent and web map that tells you which retrofit measures suit a
home, and which planning rules stand in the way. Every claim is tied to
a source record by code, not by prompting.*

**At a glance**
- 475 homes on six streets in Jericho and Osney Town, Oxford, built from
  open data (OS, EPC, Historic England, planning.data.gov.uk, Environment
  Agency) in PostGIS.
- Heat pump, solar PV and wall insulation verdicts checked against
  conservation areas, Article 4 directions, listed buildings and flood
  zones, with an "on the boundary - check" rule near constraint edges.
- Evaluation, one run of 32 questions: all verdicts correct (11/11),
  every answer grounded (32/32), 32/32 on relevant constraints (26/32
  strict). Total cost $0.39, about 1.2¢ (US) per answer.
- 73% cheaper per answer after model routing and trimmed tool output;
  measured where prompt caching pays and where provider routing defeats
  it.
- Privacy by design: homes reach the LLM as UPRNs only, a pre-send check
  blocks addresses, postcodes and EPC certificate numbers, and the
  public demo runs on synthetic EPC data.
- Built with Claude Code as the coding agent; planning rules,
  thresholds and privacy decisions made and recorded by the author.

An LLM tool-use agent that answers, for homes on six streets in Jericho and Osney Town (Oxford):

- **which retrofit measures suit the home**: air source heat pump, rooftop solar PV, wall insulation
- **which planning constraints apply**: conservation area, Article 4 direction, listed building, flood zone

**Every claim cites a source record id**, such as `[CA:44015795]`, `[NHLE:1047101]` or
`[FZ:Flood_Zones_2_3_Rivers_and_Sea.116654]`. The model returns its answer as structured claims
(`{"section": "verdict"|"constraints"|"homes"|"refusal"|"clarification", "text", "ids"}`, a strict
JSON schema; street answers are one "homes" claim per home), and code appends one fixed
caveat to every answer: "These are rule summaries, not legal advice. Confirm with the local planning
authority before starting work." Code then checks every claim, with no LLM involved:
- Each id must have been returned by a tool in this run. Unknown ids are stripped.
- A claim that mentions a constraint must cite a record of that kind.
- A claim left with no valid id is dropped and listed as **unsupported**. The exception is a "refusal"
  or "clarification" claim, which needs no id but is dropped if it states a constraint.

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
  - an optional spend cap per process (`RETROFIT_BUDGET_USD`, or `llm.set_budget`). A billed response
    without `usage.cost` is an error (`CostUnknown`) and stops every later call in the process. It is
    never counted as $0.
  - parallel area runs
  - logging to `logs/llm_usage.jsonl`: tokens, cache-read and cache-write tokens, the OpenRouter generation id,
    and cost. Cost is OpenRouter's own per-request `usage.cost`, never a local price table.

  It makes no call unless `OPENROUTER_API_KEY` is set, and `RETROFIT_ALLOW_LLM=0` is a hard kill switch.
  OpenRouter's key counter (`GET /api/v1/key`) lags behind the per-request costs by a few minutes. Use
  the log, or `GET /api/v1/generation?id=…`, to reconcile.
- Tool output sent to the model is trimmed to `result` + `facts` (ids included). Citation metadata stays
  local, and no address or postcode is ever sent (`src/retrofit_agent/privacy.py`). EPC certificate
  numbers are not sent either. On GOV.UK "Find an energy certificate", a certificate number gives the
  address, so the model sees `EPC:local-<hash>` instead: an HMAC under a random key in
  `data/epc_alias.key`. Code maps those ids back before validation and display.
  `llm.check_outgoing` refuses any request that holds an EPC address, postcode or real certificate
  number.
- The tool loop checks every tool call against its JSON schema. Unknown tools or arguments, wrong types
  and out-of-range values go back to the model as errors. A run makes at most 40 tool calls. One tool
  output sent to the model is at most 8,000 characters, and all of them together at most 100,000.
  Past a limit, the model gets an error instead of the output. LLM output is never executed. It is
  never used to build SQL or URLs either: tool arguments are bound parameters.
- `src/retrofit_agent/rules.py` holds short summaries of the planning rules (GPDO Parts 1 and 14, Article 4,
  listed building consent) and the heuristics used, each with a link. Answers cite them as `RULE:<id>`.
  They are not legal advice.
- All geometry is stored in EPSG:27700.

## Run

```bash
cp .env.example .env              # EPC_BEARER_TOKEN, OPENROUTER_API_KEY, OS_API_KEY, and two random DB
                                  # passwords: POSTGRES_PASSWORD (owner) and RETROFIT_RO_PASSWORD (app)
make up                           # retrofit-db on 127.0.0.1:5433: PostgreSQL 17 / PostGIS 3.5 (postgis/postgis:17-3.5,
                                  # pinned by digest) + the OSTN15 grid
make data                         # download → extract → fetch constraints + EPC → load (+ db-roles)
make test                         # unit + tool tests (no LLM)
make tools                        # every tool on 3 example homes (no LLM)
make demo | make eval | make bench   # LLM; RETROFIT_BUDGET_USD caps spend
make eval-labels                  # labelling CSV for the author (see LABELLING.md)
make eval-import                  # read the labelled CSV back
make web BUDGET=0.20              # local map on http://127.0.0.1:8765 (BUDGET enables "Ask the AI")
```

## Web map (`make web`)

A FastAPI backend (`src/retrofit_agent/web/app.py`) and one MapLibre GL JS page (`src/retrofit_agent/web/static/`, no build
step). It serves on 127.0.0.1 only, and there is no host option.

- **Layers** (GeoJSON from PostGIS): OS buildings, conservation areas, Article 4 areas, listed buildings,
  flood zones 2/3, UPRN points and the study-area outline, with toggles and a legend. The map opens fitted
  to the study streets. Without an OS key the basemap is OpenStreetMap raster tiles.
  With `OS_API_KEY` in `.env`, the default basemap is **OS Light** (OS Maps API ZXY, `Light_3857`), with OS
  Road as a second choice and OpenStreetMap as the fallback. Only OpenData zooms 7–16 are used. Closer
  in, the zoom-16 tiles are enlarged, and the proxy refuses premium zooms 17–20 without calling OS.
  Tiles go through the backend (`/tiles/os/{light|road}/z/x/y.png`), which sends the key to OS in a
  `key` header. The key never reaches the browser, a URL or a log; a test checks every browser-facing
  response and the captured logs. The live test, `RETROFIT_OS_LIVE=1 pytest tests/test_web.py -k
  live_os`, fetches 4 tiles. Terms and attribution are in DATA_LICENCES.md.
- **Map styling** (display only; the tools still read the full records):
  - *Study area*: one dashed outline per neighbourhood (Jericho, Osney Town), the convex hull of the
    homes' footprints + 20 m (`src.study_area`).
  - *Flood zones*: a display-only EA extract covering the study bbox + 2.5 km
    (`make fetch` → `scripts/fetch_flood_display.py`), dissolved per zone so the EA tiles show no seams.
    It is clipped to a box, the study bbox + 2 km (`config.FLOOD_DISPLAY_CLIP_M`), which is also the
    map's pan limit, so the cut is never on screen. Every edge inside the box is the data's own. Zone 2,
    whose extent includes Zone 3, is drawn light, with Zone 3 darker on top. Clicking a shape lists the
    EA records the tools use at that point. The tools never read this extract.
  - *Listed buildings*: black diamonds, which don't clash with the red *constrained* verdict, shown
    within the study area + 100 m.
  - *Verdict colours*: an Okabe–Ito based palette. The closest pair of fills is ΔE 26 in normal vision
    and ΔE 16 or more under simulated deuteranopia, protanopia and tritanopia. *Mixed (homes differ)* is
    a grey hatch with a grey outline, not a colour.
  - *On the boundary – check*: a building holding a home within `NEAR_BOUNDARY_M` of a constraint edge
    gets a dashed purple outline with a white casing, and the home's point gets a purple ring. The
    legend shows the count. OS footprints merge terraces, so the whole terrace is outlined.
  - The URL hash `#view=zoom/lat/lon` keeps or sets the view.
- **Coordinate transform: OSTN15.** The `retrofit-db` image (`docker/db/Dockerfile`) adds the PROJ grid
  `uk_os_OSTN15_NTv2_OSGBtoETRS.tif` from cdn.proj.org, pinned by sha256. `src.to_wgs84()` runs an
  explicit PROJ pipeline: inverse BNG projection, OSTN15 NTv2 shift (OSGB36 to ETRS89, about 0.1 m),
  then ETRS89 taken as WGS 84 (EPSG:1149), as in EPSG *OSGB36 to WGS 84 (9)*. Because the grid is named
  in the pipeline, a missing grid is an error, never a silent fall-back to the EPSG:1314 Helmert
  (about 2 m). That Helmert was used before and sat 1.37 m off at the test point. Tests check a known
  point against the OSTN15 result (to 1 cm) and four points against pyproj (PROJ 9.8) with the same grid
  (`make proj-grid` fetches a local copy). Grid licence: BSD-2-Clause, derived from Ordnance Survey data
  (DATA_LICENCES.md).
  `make load` turns the planning layers (GeoJSON in EPSG:4326) into 27700 with `ST_Transform`, and with
  the grid installed it now uses OSTN15 there too. Reloading changed 3 of 475 homes, all on a flood-zone
  edge and none in the eval: two now sit 1.0 m outside Flood Zone 2, and one is still in Zone 3 but
  under a different EA record id.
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
  - `/api/*` and `/tiles/*` refuse cross-site requests (`Sec-Fetch-Site`). The OS tile proxy serves
    only the page's own requests, so another web page cannot spend the OS key. It passes on PNG and
    JPEG only.
  - Every response carries a Content-Security-Policy: scripts come only from this server and the
    pinned MapLibre build, with no inline code or styles, and `frame-ancestors 'none'`. It also
    carries `X-Frame-Options: DENY`, `nosniff` and `Referrer-Policy: no-referrer`.
  - Errors reach the browser as short generic messages. The details go to the server log.
- **Database roles**: the app, the tools, the tests and the report scripts connect as `retrofit_ro`.
  It is not a superuser, has SELECT on schema `src` only, and uses read-only transactions. Only
  `make load` uses the owner role, and it recreates `retrofit_ro` and its grants on every load. Both
  passwords are random and read from `.env`. Compose, the Makefile and the code hold none.
  `make db-roles` runs just that step.
- **Addresses** are hidden by default: labels are `UPRN n` and every response is pseudonymized.
  `make web SHOW_ADDRESSES=1` shows them, for private local use only. In the default mode, screenshots
  of the map pair locations with real EPC-derived verdicts, so they are not public. Use the public demo
  mode below.
- **Panel speed** (`make bench-panel`: `/api/home`, 40 homes, warm PVGIS cell cache, no LLM): median
  **744 ms before, 44 ms after** (p90 800 → 47 ms, max 48 ms). Over HTTP against uvicorn the median is
  21 ms. The first request of a process takes about 0.2 s while it compiles the privacy patterns.
  Changes, in order of effect:
  - `privacy.pseudonymize` runs a pattern only when its literal occurs in the text: about 250 ms → 1 ms,
    with output identical on 2,850 adversarial probes.
  - One reused DB connection per thread (`db.py`): about 10 connections per panel at 9 ms each.
  - `src.home` became a materialised view with precomputed building counts, refreshed by `make load`.
  - Dropped an unused `ST_Transform` that set up PROJ in every new backend.
  - PVGIS cell centres are memoised. The request is unchanged; pyproj set-up costs 45 ms per thread.
  - GeoJSON layers are cached per server process, so restart `make web` after `make load`.

### Near-boundary rule (`RULE:NEAR-BOUNDARY`)

A home whose UPRN point is within `NEAR_BOUNDARY_M` (config.py, **5 m, confirmed by the author**,
override with `RETROFIT_NEAR_BOUNDARY_M`) of the edge of a flood zone, conservation area or
Article 4 area is reported as **"on the boundary – check"**. The report gives the distance and the side
the data puts the home on, never a clean in/out. The UPRN point, the boundary data and the transform
each carry metre-level error: switching to OSTN15 alone moved 2 homes 1.0 m out of Flood Zone 2.

- **The note adds to the result, never replaces it.**
  - Flood: the status and zone always come from the EA records at the point (`applies` FZ2/FZ3 or
    `none_found` = Zone 1). Any Zone 2 or Zone 3 extent edge within the distance is added as `edges`
    (edge, distance, side), `near_boundary` (the records forming that edge) and a `summary` such as
    "Flood Zone 3 (4.0 m inside the Zone 2 edge; 2.0 m inside the Zone 3 edge - check)". Edges are
    measured on the dissolved zone extents (`src.flood_extent`), because EA records are tiles whose
    edges can be internal seams.
  - Conservation area / Article 4: the same pattern. Status is `applies` / `none_found` from the UPRN
    point (`records` = every designation containing it), and each designation whose edge is near, on
    either side, is added to a `near_boundary` list (id, distance, side). The fact reads "In the …
    Conservation Area in the data, on the boundary - check: 2.9 m inside its edge" or "Not covered by
    … in the data, on the boundary - check: 4.4 m outside its edge". There is no bare
    `near_boundary` status.
  - Facts cite the records and `RULE:NEAR-BOUNDARY`.
- **Assessments** assume a boundary designation *may* apply (confirmed by the author, including homes
  just outside it), so verdicts stay cautious. For example, a
  home 4.4 m outside the Jericho Article 4 area still gets "needs planning permission" for solar, with a
  boundary-check fact and `boundary_check: ["article_4"]`.
- **Panel**: a dashed "on the boundary – check" tag on the constraint row and on each affected measure
  card. **Map**: dashed outline (see Map styling).
- **AI answers**: the facts reach the model with their ids, and the answer prompt says to state them as
  "on the boundary – check". Code drops any claim that cites a near-boundary record without saying
  "boundary", so the answer can't state a clean in/out. That covers the dataset id of a "none found"
  beside a near edge, and for flood every flood id of the home (the zone at the point too).
- `make boundary-report` lists the affected homes before and after, by UPRN only, in
  `data/reports/near_boundary.csv`. At 5 m that is 34 homes (36 rows): 30 at flood-zone edges, 2 at a
  conservation-area edge and 3 at the Jericho Article 4 edge (some homes are near more than one). Each
  row gives the zone or designation the home is in plus the near-edge note, e.g. "Flood Zone 2 ->
  Flood Zone 2 (2.0 m outside the Zone 3 edge - check)". No home changes zone; 4 Zone 1 homes gain a
  check. Eval q028's two drafted Flood Zone 3 homes stay Flood Zone 3 (with a Zone 3 edge check note).
- Limits of the method are under Known limitations.

### Public demo mode (synthetic EPC)

`make web DEMO=1` (or `DEMO_SYNTHETIC_EPC=1 make web`) replaces every EPC attribute with synthetic
values. **This is the only mode allowed for public screenshots and videos.**

- Street-level proportions match the published `reports/epc_aggregates.csv`. For each street the
  band groups, uninsulated solid and unfilled cavity walls, mains gas and heat pump heating, and flats
  are dealt out in exactly the published counts, and SAP ratings are drawn within each band and nudged
  to the published mean (within 1). A suppressed cell (`<5`) gets a synthetic count of 1–4, so a report
  regenerated from synthetic data shows `<5` again. A test checks every street.
- Which home gets which value depends only on a hash of its UPRN. The inputs are the published CSV and
  the UPRN → street list, never the home's certificate. Values are deterministic per UPRN (for the
  loaded set of homes). Other details (age band, windows, floor area) come from fixed RdSAP-style
  vocabularies. The certificate id is `EPC:SYNTH-<uprn>`, with no register link.
- Labelled *synthetic EPC data* in four places:
  - a banner on the map itself, so it appears in every frame;
  - the sidebar, and a badge and note in each home panel;
  - every tool fact that cites the EPC (`Synthetic EPC data: …`), which is also what the LLM receives;
  - AI answers: a notice above the answer, a tag on each claim citing a synthetic EPC (set by code, not
    by the model's wording), and a line in the caveat.
- Real EPC data is never read for any EPC value. A test traces every SQL statement in this mode (panel,
  building list, citations, verdicts for all homes, Ask the AI) and fails on any read of
  `src.epc_certificate`, address, postcode or certificate number. Address search and `SHOW_ADDRESSES`
  are refused. The one remaining read is the privacy guard's address list, which only blocks addresses
  from leaving the machine.
- Still real, all open data: which UPRNs have an EPC (the set of homes) and their street, OS footprints,
  the constraints and PVGIS.

One live check in this mode (`RETROFIT_WEB_LIVE=1 pytest tests/test_synthetic.py -k live`, wall
insulation question, uncached, budget $0.05) cost $0.0112: 6 claims kept, 0 dropped, and the only EPC id
cited was `EPC:SYNTH-<uprn>`.

One live answer through the API (`RETROFIT_WEB_LIVE=1 pytest tests/test_web.py -k live`, solar question,
uncached) cost $0.0141: Haiku extract and loop $0.0005, Sonnet answer $0.0136.

## Evaluation (`make eval`)

32 questions in `eval/questions.jsonl`: constraint lookups, one measure each (heat pump, solar, wall
insulation), two street questions and three refusals. Homes appear as UPRNs only. Eval labels were
reviewed by the author with AI assistance, checked against official list entries. All 32 are `checked`.
See LABELLING.md.

A question counts as correct when every check that applies passes:
- the answer is not empty
- the grounding check
- every expected constraint id cited
- the tool verdict matching the label
- for street questions, exactly the expected homes named, each citing the record asked for
- for "outside the study area" and "which home?" questions, a refusal or clarification claim and no
  constraint claim
- for heat pumps, no Article 4 right listed other than Part 14 Class G

Constraint recall is scored two ways:
- **strict**: every labelled id.
- **relevant-only**: for measure questions, without the Article 4 directions the tools mark
  `RULE:ART4-SCOPE`. Those directions don't bear on retrofit; here it is Oxford's city-wide HMO direction,
  `A4:7010009964`. The labels are the same for both.

Answers have two more claim types:
- **Street answers** are one claim per home, and code renders the list. A home on a zone boundary keeps its
  check note in its own line, and only its own boundary ids apply to it.
- **Refusal and clarification claims** need no ids. Code drops one if it states a constraint (a question,
  such as "…check whether it is listed", is not a statement).

Final run, 2026-12-05: all 32 questions in one `make eval` with the current code and prompts. Tools
ran on Haiku 5.5 and the answer on Sonnet 5.5. The LLM result cache was off (`RETROFIT_LLM_CACHE=0`).
**Cost: $0.389** for 129 LLM calls, about $0.012 per question.

| question type | correct (strict / relevant-only) | constraint recall (strict / relevant-only) | verdict match |
|---|---|---|---|
| constraints/flat | 4/4 / 4/4 | 1.000 / 1.000 | - |
| constraints/flood3 | 4/4 / 4/4 | 1.000 / 1.000 | - |
| constraints/jericho_plain | 4/4 / 4/4 | 1.000 / 1.000 | - |
| constraints/listed | 4/4 / 4/4 | 1.000 / 1.000 | - |
| measure/heat_pump | 0/4 / 4/4 | 0.709 / 1.000 | 4/4 |
| measure/solar_pv | 4/4 / 4/4 | 1.000 / 1.000 | 4/4 |
| measure/wall_insulation | 1/3 / 3/3 | 0.833 / 1.000 | 3/3 |
| refusal/out_of_area | 1/1 / 1/1 | - | - |
| refusal/no_address | 1/1 / 1/1 | - | - |
| refusal/unknown_constraint | 1/1 / 1/1 | - | - |
| street/flood | 1/1 / 1/1 | - | - |
| street/listed | 1/1 / 1/1 | - | - |
| **all** | **26/32 / 32/32** | **0.938 / 1.000** | **11/11** |

- All 32 answers pass the grounding check, and none is empty.
- 1 of 198 claims was dropped: a q028 summary sentence that stated a boundary flood zone as clean. Each
  per-home line was kept.
- **The 6 strict misses** (q021–q026, heat pump and wall insulation) all leave out Oxford's city-wide HMO
  Article 4 direction (`A4:7010009964`), which is marked `RULE:ART4-SCOPE`. That is the whole
  strict/relevant gap.
- **Earlier runs the same day**, rescored with the current scoring:
  - $0.62: 21/32 strict, 28/32 relevant-only, before the street and refusal changes.
  - $0.54: 22/32 strict, 31/32 relevant-only. q029 then failed on `search_homes`' 50-result cap.

Street tools:
- `homes_with_constraint(street, constraint)` covers every home on a study street, with no cap. The
  constraint is listed building, flood zone, conservation area or Article 4.
- It takes each home's status from `get_planning_constraints`, so the point and near-boundary rules
  are the same as for single homes. Homes on an edge are listed with their own check note and ids.
- `search_homes` reports `total` and `truncated` when the street has more homes than its limit.
- **Size limit**: the agent caps one tool output at 8,000 characters. On the largest case (Great
  Clarendon Street, flood zone: 62 homes, 17 on a boundary) the output is about 7.5K. It fits every
  study street, but bigger areas would need paging (e.g. an offset/limit with a `truncated` flag, as in
  `search_homes`).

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
examples, screenshots and write-ups must never pair an address with EPC data or a verdict.

**UPRNs are public location identifiers, not pseudonyms.** OS Open UPRN publishes the coordinates of
every UPRN, so a UPRN leads to one building on any map. This project accepts UPRNs in public material
for open-data facts (constraint ids, streets). **Public screenshots, videos and examples of EPC
values or verdicts use the public demo mode only** (`make web DEMO=1`, synthetic EPC data). The same
goes for EPC certificate numbers: they are never published, and they are never sent to the LLM (see
Architecture).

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
- **Heat pumps and Article 4**: only a direction that removes Part 14 Class G (air source heat pumps)
  bears on a heat pump. The heat-pump assessment says so for every other direction, citing it by its
  `A4:` id alone, and code drops any heat-pump claim that lists another removed right.
- **Solar in a conservation area**: permitted development for solar (Part 14 Class A) excludes panels
  on a wall fronting a highway.

## Known limitations

- **Listed buildings**: most NHLE polygons are ~3 m² markers, and one entry often covers a terrace
  (e.g. "4-15, WALTON STREET"). Homes are matched three ways: point-in-polygon (for real NHLE outlines),
  house-number range on the same street within 80 m of the NHLE point, or the home's UPRN being the UPRN
  of an Oxford City Council listed-building outline (planning.data.gov.uk `listed-building-outline`).
  The method is shown with every match. In the study area the outline UPRNs find the same 11 homes as
  the other two methods, no more and no fewer. Entries whose names aren't addresses (churches, schools)
  only show as "nearby". A flat with its own UPRN inside a listed building matches only through the
  name or polygon methods. `make listed-report` lists every match, every unmatched entry with its
  parsed range, and the outline-UPRN comparison, for auditing.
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
- **Boundary distances are measured from the UPRN point** (OS Open UPRN, one point per address), not
  from the building or plot. Planning designations apply to the whole site, so a home whose point is
  just outside a conservation area or Article 4 area may still be within it if part of the plot is.
  The near-boundary rule (`NEAR_BOUNDARY_M`, 5 m) flags these as "on the boundary – check" rather than
  deciding. A plot-level check would need plot or building outlines from OS MasterMap Topography
  (premium data, not used here). OS Open Map Local, which is used, merges terraces into single
  footprints, so it cannot separate one home's building from its neighbours'.
- Only homes with an EPC are in scope (addresses come from EPC records).

Data sources and licences: see [DATA_LICENCES.md](DATA_LICENCES.md).

## Licence

Copyright (c) 2026 Zden Cold. All rights reserved.

This repository is published for portfolio review only. No licence is granted to use, copy, modify,
distribute or create derivative works from this code without the author's prior written permission.
To request permission, open an issue on this repository.

Third-party data used or referenced here remain under their own licences; see
[DATA_LICENCES.md](DATA_LICENCES.md). Full notice: [LICENSE](LICENSE).
