# CLAUDE.md: retrofit-constraints-agent

Portfolio project: an LLM tool-use agent that answers, for homes on six streets in Jericho and Osney
Town (Oxford), which retrofit measures suit a home (heat pump, solar PV, wall insulation) and which
planning constraints apply (conservation area, Article 4, listed building, flood zone). Every claim
cites a source record id. README.md has the architecture and measured costs; LABELLING.md covers the
eval labels.

## Hard rules (owner decisions, do not relax)

- **Separate from ~/projects/planning-app**: no code or data from it.
- **Docker**: never touch the `planning-db` container or port 5432. This project uses the container
  `retrofit-db` on `127.0.0.1:5433`, built from `docker/db/Dockerfile` (PostGIS + OSTN15 grid). The user
  is not in the docker group: ask them to run `make up`.
- **Secrets**: `.env` holds `EPC_BEARER_TOKEN` and `OPENROUTER_API_KEY`. Never print or commit them.
  Read them via `config.secret()`.
- **git**: private remote `origin` = github.com/ppenev15/retrofit-constraints-agent (PRIVATE). Never make it
  public. Commit and push only when asked. Commit email: the GitHub noreply address.
- **EPC data**: never commit EPC rows, addresses or postcodes. Only street-level aggregates
  (`reports/epc_aggregates.csv`) are published.
- **Public material** (README, examples, screenshots, write-ups, tests, comments): never pair an address
  with EPC data or a verdict. Use UPRNs or street aggregates. In examples use synthetic addresses
  ("7 Example Street"). `tests/test_no_epc_addresses.py` fails on any tracked or staged file containing an
  EPC address or postcode. It has caught real addresses in comments and tests several times.
- **LLM privacy**: homes go to the LLM by UPRN only, and no address or postcode ever leaves the
  machine. EPC certificate numbers go only as `EPC:local-<hash>` aliases (HMAC, key in
  `data/epc_alias.key`), and code maps them back locally. `privacy.py` pseudonymizes questions and
  trims tool output, and `llm.check_outgoing` refuses any request containing an EPC address, postcode
  or real certificate number. `tests/test_llm_privacy.py` and `tests/test_security.py` cover this.
- **UPRNs** are public location identifiers (OS Open UPRN publishes their coordinates). Public
  material of EPC values or verdicts uses `make web DEMO=1` only.
- **DB roles**: the app, tools, tests and scripts use the read-only `retrofit_ro` (`DATABASE_URL`).
  Passwords come from `.env` (`POSTGRES_PASSWORD`, `RETROFIT_RO_PASSWORD`). Never hard-code them.
  Only `scripts/load.py` uses the owner role (`ADMIN_DATABASE_URL`). Don't give the app write access.
- **PVGIS**: sends only the centre of the home's 100 m grid cell, at 1 kWp. Never send a home's
  coordinates.
- **Citations**: a constraint is never stated without its record id. A claim without a valid id is
  dropped as "unsupported". Keep this strict.
- **Spend**: the owner sets a budget for every step that makes LLM calls. Use `RETROFIT_BUDGET_USD` /
  `--budget`. The key limit is $3. Show model prices before the first call on a new model.
- **Rule texts** (`rules.py` and the rule wording in `tools.py` facts): change them only when the owner asks.
- **Eval labels**: never edit them. The owner labels through `data/eval/labelling.csv` + `make eval-import`.

## Layout

- `src/retrofit_agent/`
  - `config.py`: paths, bbox, `STUDY_STREETS`, `study_street_of()`
  - `tools.py`: tools over PostGIS + PVGIS; every fact carries cite ids. `homes_with_constraint` answers
    street questions with no cap.
  - `rules.py`: `RULE:` ids
  - `grounding.py`: sentence checker, `missing_constraint_kinds`
  - `agent.py`: extract → Haiku tool loop → Sonnet structured claims → validate/render, plus a fixed caveat
  - `llm.py`: OpenRouter client with routing, caching, provider pin, budget, usage log
  - `privacy.py`
  - `pvgis.py`
  - `listed_match.py`: parses NHLE entry names
  - `labelling.py`: eval CSV export/import
  - `db.py`: one reused autocommit connection per thread (tools + web)
  - `synthetic.py`: public demo mode (`DEMO_SYNTHETIC_EPC=1`), synthetic EPC per UPRN
  - `web/app.py` + `web/static/`: local map (FastAPI + MapLibre, no build step); see README "Web map"
- `scripts/`: one per make target (`_common.py` handles redaction/display; output shows `<UPRN n>` unless
  `--show-addresses`)
- `sql/schema.sql`: schema `src`; materialised views `src.home`, `src.study_area`, `src.flood_zone_display`
  (refreshed by `make load`); `src.to_wgs84()` (OSTN15 pipeline, errors without the grid)
- `data/`: gitignored (raw, extracts, EPC certs, caches, eval private files)
- `logs/llm_usage.jsonl`: gitignored

## Commands

`make up | data | load | db-roles | test | tools | demo | eval | eval-labels | eval-import | bench | bench-panel | boundary-report | aggregates | listed-report | web | proj-grid`

- Tests: `make test` (sets `RETROFIT_ALLOW_LLM=0`). DB-backed tests need `retrofit-db` up.
- Web: `make web BUDGET=0.20` serves http://127.0.0.1:8765 (loopback only; no BUDGET means Ask the AI
  is off). Live API test: `RETROFIT_WEB_LIVE=1 uv run pytest tests/test_web.py -k live` (about $0.014).
- Public demo: `make web DEMO=1` (synthetic EPC). This is the only mode for public screenshots/videos.
  Live check: `RETROFIT_WEB_LIVE=1 uv run pytest tests/test_synthetic.py -k live` (about $0.011).
- `RETROFIT_LLM_CACHE=0` bypasses the local LLM result cache. Use it when measuring cost.

## Current state (2026-12-03)

- Data: 475 homes with EPCs (Walton 176, Great Clarendon 67, Cardigan 62, Canal 56, Bridge (Osney)
  88, East 26). Hythe Bridge Street is excluded. There are 11 listed-home matches (NHLE 1047101, 1392942).
- Agent pipeline: Haiku 5.5 runs extract and the tool loop. Sonnet 5.5 writes the final answer as
  JSON-schema claims (it rejects a forced `tool_choice`). Code validates and renders the claims and
  appends the fixed caveat.
- Caching: the final call is uncached by default. `make bench` measures mode A (no cache) vs mode B
  (pinned `anthropic` plus a cached system prompt). See the README section "Inference engineering"
  for the numbers.
- Demo: about $0.040 for the 3 example homes, 22 claims kept and 0 dropped.
- Spend so far (log sums): about $0.157 + $0.043 + $0.044 + $0.293 (bench) + $0.040 + $0.014 (web live
  test) + $0.011 (synthetic live test) + $0.618 + $0.538 + $0.012 + $0.389 (evals 2026-12-05), roughly $2.16 of $3.
- Web map: added 2026-12-03 (FastAPI + MapLibre 5.24.1 from unpkg with SRI). Fixes on 2026-12-03:
  - Transform is OSTN15 (grid in the image).
  - Public demo mode with synthetic EPC.
  - Panel median 744 → 44 ms.
  - Styling: dissolved and clipped flood zones, study-area outline, listed buildings as black diamonds
    within 100 m, opens on the study streets.
  OS basemap (key in .env): OS Light is the default, with OS Road as an option. OpenData zooms 7–16
  only, above that zoom-16 tiles are enlarged. The key goes in a header through the proxy. Live test:
  `RETROFIT_OS_LIVE=1` (4 tiles). The OS logo, terms and error links are shown (link URLs
  confirmed by the owner). The OS Data Hub plan and API terms are not verified by hand.
- Near-boundary rule (owner decisions, 2026-12-03): `NEAR_BOUNDARY_M` = 5 m (confirmed). Distances
  are measured from the UPRN point (owner: keep this method). A near edge **adds** a check note
  to the result and never replaces it. Flood always keeps the zone at the point plus `edges`/`summary`,
  e.g. "Flood Zone 3 (4.0 m inside the Zone 2 edge - check)". CA/A4 follow the same pattern: status
  applies/none_found from the point plus `near_boundary` entries (id, distance, side); there is never
  a bare near_boundary status, and labels have no such status. Near-but-outside counts as
  possibly applying in verdicts (confirmed). Code drops a claim that states a near-boundary record
  as a clean in/out (for flood, any flood id once an edge is near). `make boundary-report` (34 homes
  at 5 m). Eval q028's drafted FZ3 homes stay FZ3. The owner's labelling CSV was not changed.
- Synthetic EPC matches the published street aggregates. The flood display uses a wider EA extract
  clipped to the pan-limit box. The OS logo and links are shown.
- Reloading with OSTN15 moved 3 homes at flood-zone edges (2 now outside FZ2, 1 has a different FZ3
  record id). None is in the eval.
- Eval: 32 questions, all checked. q029 was checked by the owner 2026-12-05. Scoring (owner, 2026-12-05):
  - Strict and relevant-only constraint recall; relevant-only excludes `RULE:ART4-SCOPE` directions in
    measure questions. Report both everywhere.
  - Empty answers fail.
  - Street answers are one "homes" claim per home, checked against that home's own boundary ids.
  - "refusal"/"clarification" claims need no ids but may state no constraint.
  Runs: before $0.62, after $0.54. q029 was re-run 2026-12-05 ($0.0115) with the new street tool
  `homes_with_constraint` (every home on a street with a given constraint, no cap; `search_homes` now
  reports `truncated`). Final single run of all 32 (2026-12-05, cache off, $0.389,
  129 calls): 26/32 strict, 32/32 relevant-only. The strict misses are q021–q026 leaving out the HMO
  A4. README "Evaluation" has the per-type table. `scripts/eval.py --rescore <results files>` rescores
  saved runs with no LLM. `homes_with_constraint` output peaks at ~7.5K of the 8K cap (Great Clarendon
  flood); larger areas need paging.
- Listed matcher 3 (2026-12-05): `outline_uprn`, from the UPRNs in Oxford City Council's
  `listed-building-outline` (planning.data.gov.uk, OGL). It finds the same 11 homes, with no additions.
  The q029 candidates NHLE 1051618 (UPRN 100120841706) and 1392943 (UPRN 100121296175) are not EPC
  homes: no EPC certificate in the fetched data.
- Rule wording (owner, 2026-12-05):
  - Solar in a CA: "PD (Part 14 Class A) excludes panels on a wall fronting a highway".
  - Heat-pump answers never list Article 4 rights other than 14G. The tool fact cites the A4 id only, and
    code drops a heat-pump verdict claim that lists another right. In a heat-pump-only answer this
    applies to every claim.

- Security review (2026-12-04, `docs/security-review.md`, untracked through `.git/info/exclude`):
  fixed. Certificate aliases; cached responses holding real certificate numbers deleted (23 of 81);
  commit email set to the GitHub noreply address with history rewritten; security headers/CSP;
  same-origin `/api` and `/tiles`; image-only tile proxy; a missing LLM cost raises `CostUnknown`;
  tool arguments checked against schemas with caps (40 calls, 8K/100K chars); read-only DB role;
  generic browser errors. DB (2026-12-04): random owner and app passwords from `.env`;
  `postgis/postgis:17-3.5` pinned by digest (PG 17.5, PostGIS 3.5.2, PROJ 7.2.1), new volume
  `retrofit_pgdata17`. The old PG 16 volume is kept for rollback until the owner removes it. Tool
  results for all 475 homes and all map layers were byte-identical before and after.

## Next steps

1. `make eval-labels` with `FORCE=1` only if asked, since it overwrites the owner's CSV.
4. Open items:
   - Verify the EA flood-map and PVGIS licences by hand (DATA_LICENCES.md marks them as not verified).
   - Decide whether area runs should use mode B by default.
   - The second-line checker can still flag multi-sentence claims.
