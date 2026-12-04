# Container: retrofit-db on 127.0.0.1:5433 (never planning-db / 5432).
PY := uv run python
.PHONY: up down db-roles proj-grid bench-panel boundary-report download extract fetch load data test tools demo eval eval-labels eval-import bench aggregates listed-report web

up:          ## build (adds the OSTN15 grid) and start PostGIS (needs docker group or sudo)
	docker compose up -d --build --wait

down:
	docker compose down

OSTN15 := uk_os_OSTN15_NTv2_OSGBtoETRS.tif
proj-grid:   ## local copy of the OSTN15 grid for the pyproj cross-check test (the DB image has its own)
	mkdir -p data/proj
	curl -sSfL -o data/proj/$(OSTN15) https://cdn.proj.org/$(OSTN15)
	echo "5d6ed64d2119952c4c559fa1fccbc594b6520fc3ec3ef2fc10be13202c4384fa  data/proj/$(OSTN15)" | sha256sum -c

download:    ## OS OpenData (no key): Open Map Local SP tile + Open UPRN
	mkdir -p data/raw/os_openmap_local/x data/raw/os_open_uprn
	curl -sSL -o data/raw/os_openmap_local/SP_shp.zip "https://api.os.uk/downloads/v1/products/OpenMapLocal/downloads?area=SP&format=ESRI%C2%AE+Shapefile&redirect"
	curl -sSL -o data/raw/os_open_uprn/osopenuprn_csv.zip "https://api.os.uk/downloads/v1/products/OpenUPRN/downloads?area=GB&format=CSV&redirect"
	unzip -q -o -j data/raw/os_openmap_local/SP_shp.zip '*/data/SP_Building.*' '*/data/SP_Road.*' -d data/raw/os_openmap_local/x

extract:     ## clip OS data to the study bbox
	$(PY) scripts/extract_os.py

fetch:       ## constraint layers + EPC certificates (EPC needs EPC_BEARER_TOKEN in .env)
	$(PY) scripts/fetch_constraints.py
	$(PY) scripts/fetch_flood_display.py
	$(PY) scripts/fetch_epc.py

load:        ## (re)build schema src and load everything into PostGIS (as the owner role), then db-roles
	$(PY) scripts/load.py

db-roles:    ## (re)create the app's read-only DB role and its grants (load does this too)
	$(PY) scripts/load.py --roles-only

data: download extract fetch load

test:        ## unit + tool tests (tool tests need the DB); never calls an LLM
	RETROFIT_ALLOW_LLM=0 uv run pytest -q

tools:       ## run every tool directly for the example homes (no LLM)
	RETROFIT_ALLOW_LLM=0 $(PY) scripts/tools_demo.py

listed-report: ## listed-building matcher audit (UPRNs only) -> data/reports/
	$(PY) scripts/listed_match_report.py

aggregates:  ## publishable street-level EPC aggregates (small cells suppressed)
	$(PY) scripts/epc_aggregates.py

demo:        ## agent answer for example questions (falls back to tools-only without a key)
	$(PY) scripts/demo.py

eval:        ## run eval/questions.jsonl through the agent; grounding + label checks
	$(PY) scripts/eval.py

eval-labels: ## write data/eval/labelling.csv for labelling (FORCE=1 to overwrite)
	$(PY) scripts/labelling.py export $(if $(FORCE),--force)

eval-import: ## read the labelled CSV back into the eval files (validates; all-or-nothing)
	$(PY) scripts/labelling.py import

boundary-report: ## homes on a constraint boundary (RULE:NEAR-BOUNDARY), before/after, UPRNs only
	RETROFIT_ALLOW_LLM=0 $(PY) scripts/boundary_report.py

bench-panel: ## web panel latency per home (/api/home, no LLM)
	RETROFIT_ALLOW_LLM=0 $(PY) scripts/bench_panel.py

bench:       ## latency / tokens / cost per question and for a parallel area run
	$(PY) scripts/bench.py

web:         ## local map on 127.0.0.1:$(or $(PORT),8765) (BUDGET=0.20 enables Ask the AI; DEMO=1 synthetic EPC, the only public mode; SHOW_ADDRESSES=1 private use)
	$(if $(DEMO),DEMO_SYNTHETIC_EPC=1) $(PY) scripts/web.py --port $(or $(PORT),8765) $(if $(BUDGET),--budget $(BUDGET)) $(if $(SHOW_ADDRESSES),--show-addresses)
