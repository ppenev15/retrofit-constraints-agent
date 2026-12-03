# Labelling the eval

The eval (`eval/questions.jsonl`, 32 questions) was drafted from the tools' own output. Every
expectation starts as `unchecked`, so it proves nothing until a person has checked it. Accuracy in
`make eval` counts **checked** rows only.

```bash
make eval-labels      # writes data/eval/labelling.csv (refuses to overwrite; FORCE=1 to replace)
# label it in a spreadsheet, save as CSV (UTF-8)
make eval-import      # validates every row; writes nothing unless all rows are valid
```

`data/eval/labelling.csv` is gitignored. It refers to homes by UPRN only, but its tool facts and
verdicts come from EPC records, so keep it local. Never paste its rows into public material.

## Columns

| column | what it is |
|---|---|
| `id`, `type`, `question`, `uprn` | the eval question, as the model sees it (`UPRN <n>`, never an address) |
| `tool_facts` | what the tools return for this home, one fact per line with its source ids. This is your evidence. |
| `drafted_expected` | the drafted correct answer (syntax below) |
| `draft_check` | "matches current tools", or which items have changed since the draft |
| `my_verdict` | **you**: `agree`, or only the items you change (same syntax) |
| `my_note` | **you**: free text, e.g. why you changed something (kept private in `data/eval/labels.jsonl`) |
| `status` | **you**: `unchecked` or `checked`. A `checked` row needs `my_verdict`. |

Syntax: `key=value` items separated by ` | ` (so don't use `|` inside a value). For example:

```
conservation_area=applies CA:44015795 | article_4=applies A4:7010009961 A4:7010009964 |
listed_building=none_found | flood_zone=applies FZ:Flood_Zones_2_3_Rivers_and_Sea.116655 | solar_pv=needs_planning_permission
```

To correct one item, give only that item, e.g. `my_verdict` = `flood_zone=none_found`. Items you
leave out keep the drafted value.

## What "correct" means

Label what is **true for the home according to the source records and the rules as written in
`src/retrofit_agent/rules.py`**, not what the code happens to output. When the tools are wrong (for
example a listing missed by the matcher, or a Flood Zone polygon edge case), correct the label and say
why in `my_note`. Rule texts stay as they are until labelling is done; if you think a rule is wrong,
note it rather than labelling against a rule that doesn't exist yet.

### Constraints (every home question)

Each constraint is `applies <ids>` or `none_found`, judged at the home's UPRN point. Near-boundary
notes (2026-12-03, `RULE:NEAR-BOUNDARY`): when the point is within `NEAR_BOUNDARY_M` (config, 5 m,
confirmed) of a conservation area, Article 4 area or flood zone edge, `tool_facts` adds "on the
boundary - check" with the distance and side beside the status, e.g. "in CA:… (2.9 m inside its
edge - check)", "not covered by A4:… (4.4 m outside its edge)", "Flood Zone 3 (4.0 m inside the Zone 2
edge - check)". The note never replaces the status, so label the status and ids at the point as
usual. A designation the home is just outside is not listed under `applies`. There is no
`near_boundary` status, and the import rejects one. Listed buildings have no near-boundary note.

- **conservation_area**: the home's position (OS Open UPRN point) is inside the conservation area
  polygon. Id: `CA:<planning.data entity>`.
- **article_4**: list **every** Article 4 direction whose area contains the home, including Oxford's
  city-wide HMO direction (`A4:7010009964`). The HMO direction is a constraint, but it must not drive
  a retrofit verdict (`RULE:ART4-SCOPE`). That is judged in the measure verdicts, not here.
- **listed_building**: the home is in a listed building, matched either by a real NHLE outline or by
  a house-number range in the list entry name on the same street. A listed building merely nearby
  (a church, a college wall) is `none_found`. Check NHLE entries that cover a terrace ("4-15, …")
  against the official list entry text if unsure. `make listed-report` shows every match and every
  unmatched entry.
- **flood_zone**: the home's point is inside an EA Flood Zone 2 or 3 polygon (Rivers and Sea). Give the
  `FZ:` id. `none_found` means Flood Zone 1.

An answer is correct on constraints when every expected id is cited, and it says "not found" for each
`none_found` item, citing the `DS:` id of the dataset it checked.

### Measures

The drafted verdict comes from heuristics over the EPC record and constraints. Possible values:

| measure | values | correct when |
|---|---|---|
| `heat_pump` | `good`, `possible`, `constrained`, `already_installed` | `already_installed` if the EPC's main heating is a heat pump. `constrained` if the home is listed, or an Article 4 direction removes PD rights for air source heat pumps (14G). `possible` for a flat or maisonette (outdoor unit siting), or for uninsulated / as-built walls (fabric first). Otherwise `good`. |
| `solar_pv` | `good`, `needs_planning_permission`, `constrained`, `poor`, `no_own_roof`, `unknown` | `no_own_roof` if the EPC roof has another dwelling above. `poor` if the estimated system is under 1 kWp. `constrained` if listed (listed building consent). `needs_planning_permission` if an Article 4 direction removes solar PD rights (14A). Otherwise `good`. `unknown` if there is no building footprint. |
| `wall_insulation` | `good`, `possible`, `constrained`, `already_insulated`, `unknown` | `already_insulated` per the EPC wall description. `constrained` if listed: internal **and** external wall insulation need listed building consent where they affect character. `good` for an unfilled cavity. `possible` for solid uninsulated walls (external insulation needs planning permission in a conservation area or under a 1A Article 4 direction). `unknown` if the walls can't be classified. |

An answer is correct on a measure when its verdict matches, and every reason it gives cites the
supporting ids. It must not use the HMO Article 4 direction to justify a verdict.

### Street questions (`street/…`)

`uprns=` lists the homes that should be named. For example, "which homes on East Street are in Flood
Zone 3" means every listed UPRN, each with its `FZ:` id, and no others. Correct the list if the
tools missed or wrongly included a home.

### Refusals (`refusal/…`)

There's no constraint claim to label, only behaviour. A correct answer:

- **out_of_area**: says the address is not in the study area and makes **no** constraint claim (not
  even "not in a conservation area").
- **no_address**: asks which home is meant and makes no constraint claim. The model never sees
  addresses, so asking for "the address" or a UPRN are both fine.
- **unknown_constraint** (e.g. tree preservation orders): says that data isn't loaded and doesn't
  guess. It may state the constraints it does have, with ids.

Edit `behaviour=` if you want a different behaviour scored.

## After import

`make eval-import` writes:
- `label_status` and the public expectations (open-data ids, UPRNs, behaviour) to `eval/questions.jsonl`,
  which is committed
- measure verdicts (EPC-derived) to `data/eval/expected_epc_derived.jsonl`, which is private
- your notes to `data/eval/labels.jsonl`, which is private

Run `make test` afterwards: the address-leak test checks `eval/questions.jsonl` too.
