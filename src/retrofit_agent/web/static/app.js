// Retrofit constraints map. Plain JS, no build step. All data text goes in via textContent.
"use strict";

// Okabe-Ito based. Every pair of fills is at least ΔE 26 apart in normal vision and 16 under simulated
// deuteranopia, protanopia and tritanopia (see README "Map styling"). "Mixed" is not a fill colour:
// it is a grey hatch with a grey outline (MIXED_HATCH).
const VERDICTS = {
  good: ["#009E73", "Good"],
  possible: ["#F0E442", "Possible"],
  needs_planning_permission: ["#E69F00", "Needs planning permission"],
  constrained: ["#B71C1C", "Constrained (listed / Article 4)"],
  already_installed: ["#0072B2", "Already installed"],
  already_insulated: ["#0072B2", "Already insulated"],
  no_own_roof: ["#CC79A7", "No roof of its own"],
  poor: ["#56B4E9", "Poor (small roof)"],
  unknown: ["#3a3a3a", "Unknown"],
  mixed: ["#6b6b6b", "Mixed (homes differ)"],
};
const MEASURE_NAMES = { solar_pv: "Solar PV", heat_pump: "Heat pump", wall_insulation: "Wall insulation" };
const NO_HOMES = "#efece5";
const MIXED_HATCH = "repeating-linear-gradient(45deg, #6b6b6b 0 1.5px, #fff 1.5px 5px)";
const BOUNDARY = "#5b2a86";   // dashed outline: a home here is on a constraint boundary (check)

// Listed buildings: a black diamond, so they never read as a verdict colour (red = constrained).
const LISTED_COLOUR = "#1f2328";
const LAYER_DEFS = [
  { id: "study_area", label: "Study area (study streets)", on: true, sw: ["#0b5cad", "line dash"] },
  { id: "flood_zones", label: "Flood zone 2 / zone 3 (darker)", on: true, sw: ["#6fa8dc", ""] },
  { id: "conservation_areas", label: "Conservation areas", on: true, sw: ["#2e7d32", "line"] },
  { id: "article4_areas", label: "Article 4 areas", on: false, sw: ["#ad1457", "line"] },
  { id: "buildings", label: "Buildings (by verdict)", on: true, sw: ["#2e8b57", ""] },
  { id: "listed_buildings", label: "Listed buildings (within 100 m)", on: true, sw: [LISTED_COLOUR, "diamond"] },
  { id: "uprn_points", label: "UPRN points", on: false, sw: ["#555", "dot"] },
];
const SUBLAYERS = {
  study_area: ["sa-line"], flood_zones: ["fz2-fill", "fz3-fill"], conservation_areas: ["ca-fill", "ca-line"], article4_areas: ["a4-line"],
  buildings: ["bld-fill", "bld-mixed", "bld-line", "bld-bnd-casing", "bld-bnd"], listed_buildings: ["lb-icon"], uprn_points: ["up-other", "up-home"],
};

const state = { cfg: null, measure: "solar_pv", verdicts: null, data: {}, citations: {}, home: null, cooldown: null };
const $ = (s) => document.querySelector(s);

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v;
    else if (k === "style") e.style.cssText = v;   // CSSOM: allowed by the CSP (no inline style attributes)
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}

async function api(path, body) {
  const opt = body === undefined ? {} : {
    method: "POST", body: JSON.stringify(body),
    headers: { "Content-Type": "application/json", "X-Retrofit-UI": "1" },
  };
  const r = await fetch(path, opt);
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.detail || `${r.status} ${r.statusText}`);
  return j;
}

// ------------------------------------------------------------------ map

let map;

function baseStyle(cfg) {
  const sources = {
    osm: { type: "raster", tiles: ["https://tile.openstreetmap.org/{z}/{x}/{y}.png"], tileSize: 256, maxzoom: 19,
           attribution: "© <a href=\"https://www.openstreetmap.org/copyright\">OpenStreetMap</a> contributors" },
  };
  // basemaps[0] is the default (OS Light when OS_API_KEY is set, else OpenStreetMap).
  const layers = [];
  for (const b of cfg.basemaps) {
    if (b.startsWith("os-")) {
      // OS OpenData zooms only (7-16). maxzoom 16: above it MapLibre enlarges the zoom-16 tiles
      // (overzoom) and never asks for a premium zoom 17-20 tile. Tiles come through our proxy (no key here).
      sources[b] = { type: "raster", tiles: [`${location.origin}/tiles/os/${b.slice(3)}/{z}/{x}/{y}.png`],
                     tileSize: 256, minzoom: cfg.os.min_zoom, maxzoom: cfg.os.max_zoom,
                     attribution: `${cfg.os.statement} | <a href="${cfg.os.terms_url}" target="_blank" rel="noopener noreferrer">OS terms</a>` +
                                  ` | <a href="${cfg.os.error_url}" target="_blank" rel="noopener noreferrer">Report an error</a>` };
    }
    layers.push({ id: `base-${b}`, type: "raster", source: b,
                  layout: { visibility: b === cfg.basemaps[0] ? "visible" : "none" } });
  }
  return { version: 8, sources, layers };
}

function verdictColour(prop) {
  const m = ["match", ["coalesce", ["get", prop], "unknown"]];
  for (const [k, [c]] of Object.entries(VERDICTS)) m.push(k, c);
  m.push(VERDICTS.unknown[0]);
  return m;
}

function diamondIcon(size = 26) {
  // Drawn at 2x for sharp edges; a white halo keeps it readable on any building fill.
  const c = document.createElement("canvas");
  c.width = c.height = size;
  const g = c.getContext("2d"), m = size / 2, r = m - 3;
  g.beginPath(); g.moveTo(m, m - r); g.lineTo(m + r, m); g.lineTo(m, m + r); g.lineTo(m - r, m); g.closePath();
  g.fillStyle = LISTED_COLOUR; g.fill();
  g.lineWidth = 3; g.strokeStyle = "#fff"; g.stroke();
  return g.getImageData(0, 0, size, size);
}

function hatchPattern(size = 12) {
  // "Mixed (homes differ)": grey diagonal hatch on white, drawn at 2x; tiles seamlessly.
  const c = document.createElement("canvas");
  c.width = c.height = size;
  const g = c.getContext("2d");
  g.fillStyle = "#fff"; g.fillRect(0, 0, size, size);
  g.strokeStyle = "#6b6b6b"; g.lineWidth = 2;
  for (const o of [-size, 0, size]) { g.beginPath(); g.moveTo(o, size); g.lineTo(o + size, 0); g.stroke(); }
  return g.getImageData(0, 0, size, size);
}

function addLayers() {
  const add = (id, data) => map.addSource(id, { type: "geojson", data, promoteId: "cite" });
  for (const d of LAYER_DEFS) add(d.id, state.data[d.id]);
  add("hl", { type: "FeatureCollection", features: [] });
  map.addImage("listed-diamond", diamondIcon(), { pixelRatio: 2 });
  map.addImage("mixed-hatch", hatchPattern(), { pixelRatio: 2 });

  // Flood shapes: dissolved per zone and clipped to a box (study bbox + 2 km) that is also the pan limit,
  // so the cut never shows; every edge inside it is the EA data's own (src.flood_zone_display).
  map.addLayer({ id: "fz2-fill", type: "fill", source: "flood_zones", filter: ["==", ["get", "zone"], "FZ2"],
    paint: { "fill-color": "#9fc5e8", "fill-opacity": 0.35, "fill-antialias": false } });
  map.addLayer({ id: "fz3-fill", type: "fill", source: "flood_zones", filter: ["==", ["get", "zone"], "FZ3"],
    paint: { "fill-color": "#3d85c6", "fill-opacity": 0.3, "fill-antialias": false } });
  map.addLayer({ id: "ca-fill", type: "fill", source: "conservation_areas",
    paint: { "fill-color": "#2e7d32", "fill-opacity": 0.06 } });
  map.addLayer({ id: "ca-line", type: "line", source: "conservation_areas",
    paint: { "line-color": "#2e7d32", "line-width": 2.2 } });
  map.addLayer({ id: "a4-line", type: "line", source: "article4_areas",
    paint: { "line-color": "#ad1457", "line-width": 1.6, "line-dasharray": [3, 2] } });
  map.addLayer({ id: "bld-fill", type: "fill", source: "buildings", filter: ["!=", ["get", "v"], "mixed"],
    paint: { "fill-color": NO_HOMES, "fill-opacity": 0.85 } });
  map.addLayer({ id: "bld-mixed", type: "fill", source: "buildings", filter: ["==", ["get", "v"], "mixed"],
    paint: { "fill-pattern": "mixed-hatch", "fill-opacity": 0.9 } });
  map.addLayer({ id: "bld-line", type: "line", source: "buildings",
    paint: { "line-color": ["case", ["==", ["get", "v"], "mixed"], "#4a4a4a", "#6b6b6b"],
             "line-width": ["case", ["==", ["get", "v"], "mixed"], 1.2, 0.5] } });
  // A home in this building is within NEAR_BOUNDARY_M of a constraint edge: "on the boundary - check".
  map.addLayer({ id: "bld-bnd-casing", type: "line", source: "buildings", filter: ["==", ["get", "bnd"], true],
    paint: { "line-color": "#fff", "line-width": 6 } });
  map.addLayer({ id: "bld-bnd", type: "line", source: "buildings", filter: ["==", ["get", "bnd"], true],
    paint: { "line-color": BOUNDARY, "line-width": 3.5, "line-dasharray": [1.2, 0.8] } });
  map.addLayer({ id: "up-other", type: "circle", source: "uprn_points", filter: ["!", ["get", "home"]],
    paint: { "circle-radius": 1.8, "circle-color": "#777", "circle-opacity": 0.6 } });
  map.addLayer({ id: "up-home", type: "circle", source: "uprn_points", filter: ["get", "home"],
    paint: { "circle-radius": 4, "circle-color": "#555",
             "circle-stroke-color": ["case", ["==", ["get", "bnd"], true], BOUNDARY, "#fff"],
             "circle-stroke-width": ["case", ["==", ["get", "bnd"], true], 2.5, 1] } });
  map.addLayer({ id: "sa-line", type: "line", source: "study_area",
    paint: { "line-color": "#0b5cad", "line-width": 2.5, "line-dasharray": [2, 1.5], "line-opacity": 0.9 } });
  map.addLayer({ id: "lb-icon", type: "symbol", source: "listed_buildings",
    layout: { "icon-image": "listed-diamond", "icon-allow-overlap": true, "icon-ignore-placement": true } });
  map.addLayer({ id: "hl-fill", type: "fill", source: "hl", filter: ["==", ["geometry-type"], "Polygon"],
    paint: { "fill-color": "#f5b301", "fill-opacity": 0.3 } });
  map.addLayer({ id: "hl-line", type: "line", source: "hl", filter: ["!=", ["geometry-type"], "Point"],
    paint: { "line-color": "#f5b301", "line-width": 4 } });
  map.addLayer({ id: "hl-pt", type: "circle", source: "hl", filter: ["==", ["geometry-type"], "Point"],
    paint: { "circle-radius": 11, "circle-color": "rgba(245,179,1,0.25)", "circle-stroke-color": "#f5b301", "circle-stroke-width": 3 } });

  for (const d of LAYER_DEFS) setVisible(d.id, d.on);
}

function setVisible(id, on) {
  for (const l of SUBLAYERS[id]) map.setLayoutProperty(l, "visibility", on ? "visible" : "none");
}

function applyVerdicts() {
  if (!state.verdicts) return;
  const m = state.measure;
  const bld = state.data.buildings, up = state.data.uprn_points;
  for (const f of bld.features) {
    const v = state.verdicts.buildings[m][f.properties.id];
    f.properties.v = v ? v.verdict : null;
    f.properties.counts = v ? JSON.stringify(v.counts) : null;
  }
  for (const f of up.features) f.properties.v = state.verdicts.homes[m][f.properties.uprn] || null;
  const bb = state.verdicts.boundary_buildings || {}, bh = state.verdicts.boundary || {};
  for (const f of bld.features) f.properties.bnd = !!bb[f.properties.id];
  for (const f of up.features) f.properties.bnd = !!bh[f.properties.uprn];
  map.getSource("buildings").setData(bld);
  map.getSource("uprn_points").setData(up);
  map.setPaintProperty("bld-fill", "fill-color", ["case", ["==", ["get", "homes"], 0], NO_HOMES, verdictColour("v")]);
  map.setPaintProperty("up-home", "circle-color", verdictColour("v"));
  renderLegend();
}

function renderLegend() {
  const ul = $("#legend");
  ul.replaceChildren();
  if (!state.verdicts) return;
  const counts = {};
  for (const v of Object.values(state.verdicts.homes[state.measure])) counts[v] = (counts[v] || 0) + 1;
  const bcounts = {};
  for (const b of Object.values(state.verdicts.buildings[state.measure])) bcounts[b.verdict] = (bcounts[b.verdict] || 0) + 1;
  const keys = Object.keys(VERDICTS).filter((k) => counts[k] || bcounts[k]);
  for (const k of keys) {
    const sw = k === "mixed" ? `background:${MIXED_HATCH};border-color:#6b6b6b` : `background:${VERDICTS[k][0]}`;
    ul.append(el("li", {}, el("span", { class: "sw", style: sw }), VERDICTS[k][1],
      el("span", { class: "n", title: "homes" }, counts[k] ? `${counts[k]} homes` : `${bcounts[k]} bldgs`)));
  }
  ul.append(el("li", {}, el("span", { class: "sw", style: `background:${NO_HOMES}` }), "No home with an EPC"));
  const nb = Object.keys(state.verdicts.boundary || {}).length;
  if (nb) ul.append(el("li", { title: "RULE:NEAR-BOUNDARY" }, el("span", { class: "sw bnd", style: `border-color:${BOUNDARY}` }),
    `On a constraint boundary – check (within ${state.verdicts.near_boundary_m} m)`, el("span", { class: "n" }, `${nb} homes`)));
  $("#verdict-status").textContent = `${MEASURE_NAMES[state.measure]} verdicts from the tools (no LLM). ` +
    "A building with homes that differ is shown as mixed.";
}

async function pollVerdicts() {
  try {
    const v = await api("/api/verdicts");
    if (v.status === "ready") { state.verdicts = v; applyVerdicts(); return; }
    if (v.status === "error") { $("#verdict-status").textContent = `Verdicts failed: ${v.error}`; return; }
  } catch (e) { $("#verdict-status").textContent = `Verdicts: ${e.message}`; }
  setTimeout(pollVerdicts, 2000);
}

// ------------------------------------------------------------------ highlight + citations

function bboxOf(geom) {
  const b = [Infinity, Infinity, -Infinity, -Infinity];
  const walk = (c) => {
    if (typeof c[0] === "number") { b[0] = Math.min(b[0], c[0]); b[1] = Math.min(b[1], c[1]); b[2] = Math.max(b[2], c[0]); b[3] = Math.max(b[3], c[1]); }
    else c.forEach(walk);
  };
  walk(geom.coordinates);
  return b;
}

function highlight(geom, fly = true) {
  map.getSource("hl").setData(geom ? { type: "Feature", geometry: geom, properties: {} } : { type: "FeatureCollection", features: [] });
  if (geom && fly) {
    const b = bboxOf(geom);
    map.fitBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 80, maxZoom: 18, duration: 600 });
  }
}

async function showCite(id, chip) {
  document.querySelectorAll(".chip.on").forEach((c) => c.classList.remove("on"));
  chip?.classList.add("on");
  const box = $("#cite-meta");
  try {
    const r = await api(`/api/cite/${encodeURIComponent(id)}`);
    highlight(r.geometry);
    const meta = { ...(state.citations[id] || {}), ...r.meta };
    if (box) {
      const dl = el("dl", {});
      for (const [k, v] of Object.entries(meta)) {
        if (v === null || v === "" || typeof v === "object") continue;
        const s = String(v);
        dl.append(el("dt", {}, k), el("dd", {}, /^https?:\/\//.test(s) ? el("a", { href: s, target: "_blank", rel: "noopener noreferrer" }, s) : s));
      }
      box.replaceChildren(el("strong", {}, id), r.geometry ? " (highlighted on the map)" : " (no map feature)", dl);
      box.hidden = false;
    }
  } catch (e) {
    if (box) { box.replaceChildren(el("span", { class: "err" }, `${id}: ${e.message}`)); box.hidden = false; }
  }
}

function chips(ids) {
  return ids.map((id) => el("span", { class: "chip", role: "button", tabindex: "0", title: "Show this record",
    onclick: (ev) => showCite(id, ev.currentTarget),
    onkeydown: (ev) => { if (ev.key === "Enter") showCite(id, ev.currentTarget); } }, id));
}

function factList(facts) {
  return el("ul", { class: "facts" }, facts.map((f) => el("li", {}, f.claim, " ", chips(f.cite))));
}

// ------------------------------------------------------------------ panel

function openPanel(...kids) {
  $("#panel-body").replaceChildren(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  $("#panel").hidden = false;
  map.resize();
}

const CONSTRAINT_NAMES = { conservation_area: "Conservation area", article_4: "Article 4",
  listed_building: "Listed building", flood_zone: "Flood zone" };

function syntheticBadge() {
  return state.cfg.synthetic_epc
    ? el("span", { class: "synth", title: state.cfg.synthetic_notice }, "synthetic EPC data") : null;
}

function syntheticNote() {
  return state.cfg.synthetic_epc ? el("p", { class: "synth-note" }, state.cfg.synthetic_notice) : null;
}

function badge(v) {
  const [c, label] = VERDICTS[v] || ["#777", v];
  return el("span", { class: "badge", style: `background:${c}` }, label);
}

async function loadBuilding(id) {
  openPanel(el("p", { class: "note" }, "Loading building…"));
  try {
    const b = await api(`/api/building/${encodeURIComponent(id)}`);
    if (b.homes.length === 1) return loadHome(b.homes[0].uprn);
    const counts = state.verdicts?.buildings[state.measure][id]?.counts;
    openPanel(
      el("h3", {}, "OS building ", chips([b.cite])),
      syntheticNote(),
      b.homes.length ? el("p", {}, `${b.homes.length} homes with an EPC in this footprint (OS merges terraces). Choose one:`)
                     : el("p", { class: "note" }, "No home with an EPC in this building."),
      counts ? el("p", { class: "note" }, `${MEASURE_NAMES[state.measure]}: ` +
        Object.entries(counts).map(([k, n]) => `${n} ${(VERDICTS[k] || [0, k])[1].toLowerCase()}`).join(", ")) : null,
      el("div", { class: "homes" }, b.homes.map((h) => el("button", { onclick: () => loadHome(h.uprn) },
        h.label, el("br", {}), el("small", {}, [h.dwelling_type, h.floor_area_m2 && `${Math.round(h.floor_area_m2)} m²`].filter(Boolean).join(" · ")),
        state.verdicts ? [" ", badge(state.verdicts.homes[state.measure][String(h.uprn)] || "unknown")] : null))),
      el("div", { id: "cite-meta", class: "cite-meta", hidden: true }));
  } catch (e) { openPanel(el("p", { class: "err" }, e.message)); }
}

async function loadHome(uprn, fly = false) {
  openPanel(el("p", { class: "note" }, `Loading UPRN ${uprn}…`));
  let h;
  try { h = await api(`/api/home/${uprn}`); } catch (e) { return openPanel(el("p", { class: "err" }, e.message)); }
  state.home = h;
  Object.assign(state.citations, h.citations);
  try { highlight((await api(`/api/cite/UPRN:${uprn}`)).geometry, fly); } catch { /* point missing */ }

  const k = h.constraints.result;
  const rows = Object.entries(CONSTRAINT_NAMES).map(([key, name]) => {
    const c = k[key] || {};
    const ids = c.records ? c.records.map((r) => r.id) : (c.checked ? [c.checked] : []);
    // flood: always the zone the data puts the home in; a near edge is added beside it
    const txt = key === "flood_zone" ? `Zone ${c.status === "applies" ? String(c.zone).replace("FZ", "") : "1 (none found)"}`
      : c.status === "applies" ? c.records.map((r) => r.name).join("; ") : "none found";
    // RULE:NEAR-BOUNDARY: never a clean in/out within NEAR_BOUNDARY_M of an edge
    const near = !c.near_boundary || !c.near_boundary.length ? null
      : key === "flood_zone"
        ? [el("span", { class: "bnd-tag" }, "on the boundary – check"),
           ` ${c.edges.map((e) => `${e.distance_m} m ${e.side} the Zone ${e.edge.slice(-1)} edge`).join("; ")} `,
           chips([...c.near_boundary.map((r) => r.id), "RULE:NEAR-BOUNDARY"])]
        : c.near_boundary.map((r) => [el("span", { class: "bnd-tag" }, "on the boundary – check"),
           ` ${r.name}: ${r.distance_m} m ${r.side} its edge `, chips([r.id, "RULE:NEAR-BOUNDARY"]), " "]);
    return el("li", {}, el("strong", {}, `${name}: `), txt, txt ? " " : null, chips(ids), near ? [" ", near] : null);
  });
  if (k.listed_buildings_nearby) {
    rows.push(el("li", {}, el("strong", {}, "Listed nearby: "),
      k.listed_buildings_nearby.map((r) => [`${r.name} (${r.distance_m} m) `, chips([r.id]), " "])));
  }

  const cards = Object.entries(h.assessments).map(([m, a]) => el("div", { class: "card" },
    el("h4", {}, MEASURE_NAMES[m], badge(a.result.suitability),
      (a.result.boundary_check || []).length ? el("span", { class: "bnd-tag", title: "Assumes the designation may apply (RULE:NEAR-BOUNDARY)" },
        `boundary – check: ${a.result.boundary_check.map((x) => CONSTRAINT_NAMES[x].toLowerCase()).join(", ")}`) : null),
    a.result.estimated_kwp ? el("div", { class: "note" }, `~${a.result.estimated_kwp} kWp, ${a.result.annual_kwh_east ?? "?"}–${a.result.annual_kwh_south ?? "?"} kWh/yr`) : null,
    a.result.options ? el("div", { class: "note" }, `Options: ${a.result.options.join("; ")}`) : null,
    factList(a.facts)));

  openPanel(
    el("h3", {}, h.label, " ", syntheticBadge()),
    syntheticNote(),
    h.building_id ? el("p", { class: "note" }, "Building ", chips([`OSB:${h.building_id}`]),
      el("button", { class: "link", style: "margin:0 0 0 6px", onclick: () => loadBuilding(h.building_id) }, "other homes in this building")) : null,
    el("h2", {}, "Planning constraints (tools)"),
    el("ul", { class: "facts" }, rows),
    el("details", {}, el("summary", {}, "Constraint facts"), factList(h.constraints.facts)),
    el("h2", {}, "Retrofit measures (tools)", state.cfg.synthetic_epc ? " · synthetic EPC data" : ""),
    ...cards,
    el("details", {}, el("summary", {}, state.cfg.synthetic_epc ? "EPC (synthetic) and building facts" : "EPC and building facts"),
      factList(h.profile.facts)),
    el("div", { id: "cite-meta", class: "cite-meta", hidden: true }),
    askBox(uprn));
}

// ------------------------------------------------------------------ Ask the AI

function askBox(uprn) {
  const L = state.cfg.llm;
  const sel = el("select", { "aria-label": "Measure" },
    el("option", { value: "all" }, "All measures"),
    Object.entries(MEASURE_NAMES).map(([k, v]) => el("option", { value: k }, v)));
  const btn = el("button", { class: "primary" }, "Ask the AI");
  const status = el("div", { class: "cost" });
  const out = el("div", { class: "answer" });
  let reason = null;
  if (!L.enabled) reason = "LLM disabled (no OPENROUTER_API_KEY or RETROFIT_ALLOW_LLM=0).";
  else if (L.budget_usd === null) reason = "No LLM budget set. Restart with: make web BUDGET=0.20";
  btn.disabled = !!reason;
  const info = () => {
    status.textContent = reason || `Sends "UPRN ${uprn}" and tool facts only (no address). ` +
      `Spent $${L.spent_usd.toFixed(4)} of $${L.budget_usd}. Limit: 1 answer per ${L.rate.min_interval_s} s, ${L.rate.max_per_hour}/hour.`;
  };
  info();
  btn.addEventListener("click", async () => {
    btn.disabled = true;
    out.replaceChildren(el("p", { class: "note" }, "Running the agent (about 10–20 s)…"));
    try {
      const r = await api("/api/ask", { uprn, measure: sel.value });
      Object.assign(state.citations, r.citations);
      L.spent_usd = r.session_spent_usd; L.rate = r.rate;
      out.replaceChildren(renderAnswer(r));
      startCooldown(btn, r.rate.wait_s);
    } catch (e) {
      out.replaceChildren(el("p", { class: "err" }, e.message));
      const m = /wait (\d+) s/.exec(e.message);
      startCooldown(btn, m ? +m[1] : 0);
    }
    info();
  });
  return el("div", { id: "ask-box" }, el("h2", {}, "Ask the AI"), el("div", { class: "ask-row" }, sel, btn), status, out);
}

function startCooldown(btn, secs) {
  clearInterval(state.cooldown);
  let left = Math.ceil(secs);
  const tick = () => {
    if (left <= 0) { clearInterval(state.cooldown); btn.disabled = false; btn.textContent = "Ask the AI"; return; }
    btn.disabled = true; btn.textContent = `Ask the AI (${left}s)`; left -= 1;
  };
  tick();
  state.cooldown = setInterval(tick, 1000);
}

function renderAnswer(r) {
  const sec = (name, title) => {
    const cs = r.claims.filter((c) => c.section === name);
    return cs.length ? [el("h4", {}, title), el("ul", { class: "facts" }, cs.map((c) => el("li", {}, c.synthetic_epc ? [el("span", { class: "synth" }, "synthetic EPC data"), " "] : null,
      c.text, " ", chips(c.ids))))] : [];
  };
  const cost = r.cost_usd === null || r.cost_usd === undefined ? "?" : `$${r.cost_usd.toFixed(4)}`;
  return el("div", {},
    r.synthetic_epc ? el("p", { class: "synth-note" }, el("strong", {}, "AI answer on synthetic EPC data. "), r.synthetic_notice) : null,
    el("p", { class: "note" }, "Sent to the LLM: ", el("em", {}, r.question_sent)),
    ...sec("verdict", "Verdict"), ...sec("constraints", "Constraints"), ...sec("homes", "Homes"),
    ...sec("refusal", "Not answered"), ...sec("clarification", "Clarification needed"),
    r.claims.length ? null : el("p", { class: "note" }, "No supported claims."),
    r.unsupported.length ? el("details", {}, el("summary", {}, `${r.unsupported.length} claim(s) dropped as unsupported`),
      el("ul", { class: "facts" }, r.unsupported.map((u) => el("li", {}, u.text, el("small", { class: "note" }, ` (${u.reason})`))))) : null,
    el("div", { class: "caveat" }, r.caveat, r.synthetic_epc ? [el("br", {}), "Synthetic EPC data: the EPC values behind this answer are generated, not this home's certificate."] : null),
    el("div", { class: "cost" }, `Cost of this answer: ${cost} (${r.llm_calls} LLM calls, ${r.cached_calls} from local cache). ` +
      `Session: $${r.session_spent_usd.toFixed(4)} of $${r.budget_usd}.`));
}

// ------------------------------------------------------------------ controls

function buildControls() {
  const ul = $("#layers");
  for (const d of LAYER_DEFS) {
    const cb = el("input", { type: "checkbox", checked: d.on, onchange: (e) => setVisible(d.id, e.target.checked) });
    const sw = el("span", { class: `sw ${d.sw[1]}`, style: d.sw[1] === "line" ? `border-color:${d.sw[0]}` : `background:${d.sw[0]}` });
    ul.append(el("li", {}, el("label", {}, cb, " ", sw, " ", d.label)));
  }
  document.querySelectorAll("#measure input").forEach((r) => r.addEventListener("change", (e) => {
    state.measure = e.target.value; applyVerdicts();
  }));
  const bm = $("#basemap");
  const names = { osm: "OpenStreetMap", "os-light": "OS Light", "os-road": "OS Road" };
  for (const b of state.cfg.basemaps) {
    bm.append(el("label", {}, el("input", { type: "radio", name: "basemap", value: b, checked: b === state.cfg.basemaps[0],
      onchange: () => {
        for (const x of state.cfg.basemaps) map.setLayoutProperty(`base-${x}`, "visibility", x === b ? "visible" : "none");
        const logo = document.getElementById("os-logo");
        if (logo) logo.hidden = !b.startsWith("os-");
      } }), names[b]));
  }
  if (state.cfg.synthetic_epc) {
    $("#q").placeholder = "UPRN (address search off in demo mode)";
    $(".sub").after(el("p", { class: "synth-note" }, state.cfg.synthetic_notice));
  }
  if (state.cfg.os) bm.after(el("p", { class: "note" }, `OS Maps: OpenData zooms ${state.cfg.os.min_zoom}–${state.cfg.os.max_zoom}; ` +
    `closer in, the zoom-${state.cfg.os.max_zoom} tiles are enlarged (no premium tiles).`));
  else bm.after(el("p", { class: "note" }, "Add OS_API_KEY to .env for the OS Maps basemap."));

  $("#panel-close").addEventListener("click", () => { $("#panel").hidden = true; highlight(null); map.resize(); });
  $("#sources-btn").addEventListener("click", openSources);

  // search
  let t;
  const q = $("#q"), res = $("#results");
  q.addEventListener("input", () => {
    clearTimeout(t);
    if (q.value.trim().length < 2) { res.hidden = true; return; }
    t = setTimeout(async () => {
      try {
        const r = await api("/api/search", { q: q.value.trim() });
        res.replaceChildren(...(r.results.length ? r.results.map((x) => el("li", {
          onclick: () => { res.hidden = true; loadHome(x.uprn, true); } }, x.label)) : [el("li", { class: "note" }, "No match")]));
        res.hidden = false;
      } catch (e) { res.replaceChildren(el("li", { class: "err" }, e.message)); res.hidden = false; }
    }, 250);
  });
  $("#search").addEventListener("submit", (e) => { e.preventDefault(); res.querySelector("li")?.click(); });
  document.addEventListener("click", (e) => { if (!$("#search").contains(e.target)) res.hidden = true; });
}

async function openSources() {
  const d = $("#sources");
  const s = await api("/api/sources");
  $("#sources-list").replaceChildren(...s.sources.map((x) => el("li", {},
    el("strong", {}, x.name), el("br", {}), x.licence,
    x.retrieved ? ` · retrieved ${x.retrieved}` : "", x.features !== undefined ? ` · ${x.features} features` : "",
    x.note ? el("span", { class: "note" }, ` · ${x.note}`) : "", el("br", {}),
    el("a", { href: x.url, target: "_blank", rel: "noopener noreferrer" }, x.url))));
  $("#transform-note").textContent = `Coordinates: ${s.transform}`;
  d.showModal();
}

function popupFor(f, lngLat) {
  const p = f.properties;
  if (f.layer.id === "sa-line") return el("div", {}, el("strong", {}, "Study area"), el("div", {}, p.name));
  if (p.zone) {
    const recs = el("div", { class: "note" }, "Looking up the EA records here…");
    api(`/api/flood_records?lon=${lngLat.lng}&lat=${lngLat.lat}`).then((r) => recs.replaceChildren(
      r.records.length ? ["EA record(s) at this point: ", chips(r.records.map((x) => x.id))]
                       : "Outside the records the tools use (display only, from the wider EA extract)."))
      .catch((e) => recs.replaceChildren(el("span", { class: "err" }, e.message)));
    return el("div", {}, el("strong", {}, p.zone === "FZ3" ? "Flood Zone 3" : "Flood Zone 2 (includes Zone 3)"), recs);
  }
  const lines = [el("strong", {}, p.name || p.cite)];
  if (p.grade) lines.push(el("div", {}, `Grade ${p.grade}`));
  if (p.pd_rights) lines.push(el("div", {}, `PD rights removed: ${p.pd_rights}` + (p.relevant_to_retrofit ? "" : " (not retrofit-related)")));
  if (p.flood_source) lines.push(el("div", {}, p.flood_source));
  lines.push(el("div", {}, chips([p.cite])));
  return el("div", {}, lines);
}

async function main() {
  state.cfg = await api("/api/config");
  map = new maplibregl.Map({ container: "map", style: baseStyle(state.cfg), bounds: state.cfg.bounds,
                             fitBoundsOptions: { padding: 20 }, hash: "view",   // #view=zoom/lat/lon
                             maxBounds: state.cfg.max_bounds });   // = flood clip box: its cut is never on screen
  map.addControl(new maplibregl.NavigationControl({ showCompass: false }));
  if (state.cfg.os) {
    // OS branding (docs.os.uk "OS API branding"): full-colour logo, fixed size, bottom-left inside the
    // map, shown while an OS basemap is visible. Statement + terms/error links are in the attribution.
    map.addControl({ onAdd: () => el("div", { class: "maplibregl-ctrl os-logo", id: "os-logo" },
      el("img", { src: state.cfg.os.logo, width: "90", height: "24", alt: "Ordnance Survey" })), onRemove() {} }, "bottom-left");
  }
  map.addControl(new maplibregl.ScaleControl({ unit: "metric" }));
  if (state.cfg.synthetic_epc) {
    // On the map itself, so every screenshot or video frame carries it.
    map.addControl({ onAdd: () => el("div", { class: "maplibregl-ctrl synth-banner" },
      el("strong", {}, "Synthetic EPC data"), " · public demo: EPC values are generated, not real"), onRemove() {} }, "top-left");
  }
  buildControls();
  const loaded = new Promise((ok) => map.on("load", ok));
  const names = LAYER_DEFS.map((d) => d.id);
  const data = await Promise.all(names.map((n) => api(`/api/layers/${n}`)));
  names.forEach((n, i) => { state.data[n] = data[i]; });
  await loaded;
  addLayers();
  pollVerdicts();

  const clickable = ["up-home", "lb-icon", "bld-fill", "bld-mixed", "a4-line", "fz3-fill", "fz2-fill", "sa-line", "ca-fill"];
  map.on("click", (e) => {
    const f = map.queryRenderedFeatures(e.point, { layers: clickable.filter((l) => map.getLayoutProperty(l, "visibility") !== "none") })[0];
    if (!f) return;
    if (f.layer.id === "up-home") return loadHome(+f.properties.uprn);
    if (f.layer.id === "bld-fill" || f.layer.id === "bld-mixed") return f.properties.homes > 0 ? loadBuilding(f.properties.id)
      : new maplibregl.Popup().setLngLat(e.lngLat).setDOMContent(el("div", {}, "No home with an EPC. ", chips([f.properties.cite]))).addTo(map);
    new maplibregl.Popup().setLngLat(e.lngLat).setDOMContent(popupFor(f, e.lngLat)).addTo(map);
  });
  for (const l of clickable) {
    map.on("mouseenter", l, () => { map.getCanvas().style.cursor = "pointer"; });
    map.on("mouseleave", l, () => { map.getCanvas().style.cursor = ""; });
  }
}

main().catch((e) => { document.body.prepend(el("p", { class: "err" }, `Failed to start: ${e.message}`)); });
