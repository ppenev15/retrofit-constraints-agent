"""Agent tools. Pure functions over PostGIS (+ PVGIS); no LLM involved.

Every tool returns:
  {"result": ..., "facts": [{"claim": str, "cite": [id, ...]}], "citations": {id: {...}}}
Citation ids:
  UPRN:<uprn>  OSB:<os building id>  EPC:<certificate number>
  CA:<planning.data entity>  A4:<planning.data entity>  PDR:<pd right code>
  NHLE:<list entry>  FZ:<EA feature id>  PVGIS:<request hash>  RULE:<rule id>
  DS:<dataset>@<retrieved date>   <- cited for "checked, nothing found" results
A constraint is only ever reported as applying together with its record id.

DEMO_SYNTHETIC_EPC=1 (synthetic.py): EPC rows come from synthetic.epc_row, cited as EPC:SYNTH-<uprn>,
every fact citing one starts "Synthetic EPC data:", and no address or postcode is read.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from retrofit_agent import grounding, pvgis, synthetic
from retrofit_agent.config import STUDY_STREETS
from retrofit_agent.config import NEAR_BOUNDARY_M
from retrofit_agent.db import connect as _conn
from retrofit_agent.rules import rule_citation

LISTED_NEARBY_M = 25.0

# Permitted-development codes whose removal can affect the three retrofit measures:
# Part 1 house alterations/roof (wall insulation, panels on roofs) and Part 14 renewables.
# An Article 4 direction removing none of these (e.g. Oxford's city-wide HMO direction, Part 3
# Class L change of use) is reported as a constraint but excluded from retrofit verdicts (RULE:ART4-SCOPE).
RETROFIT_PD_CODES = {"1A", "1B", "1C", "14A", "14G", "14H"}


@dataclass
class Evidence:
    facts: list[dict] = field(default_factory=list)
    citations: dict[str, dict] = field(default_factory=dict)

    def cite(self, cid: str, meta: dict) -> str:
        self.citations.setdefault(cid, meta)
        return cid

    def rule(self, rule_id: str) -> str:
        return self.cite(f"RULE:{rule_id}", rule_citation(rule_id))

    def fact(self, claim: str, *cites: str) -> None:
        assert cites, f"uncited fact: {claim}"
        if any(c.startswith("EPC:" + synthetic.CERT_PREFIX) for c in cites):
            claim = f"Synthetic EPC data: {claim}"
        self.facts.append({"claim": claim, "cite": list(cites)})

    def out(self, result: Any) -> dict:
        return {"result": result, "facts": self.facts, "citations": self.citations}


# EPC-derived columns of src.home. Not read in synthetic mode.
_REAL_EPC_COLS = "h.address, h.postcode, h.certificate_number"
_NO_EPC_COLS = "NULL::text AS address, NULL::text AS postcode, NULL::text AS certificate_number"


def _home(cur, uprn: int) -> dict:
    cur.execute(f"""
        SELECT h.uprn, h.street, h.building_id, {_NO_EPC_COLS if synthetic.enabled() else _REAL_EPC_COLS},
               ST_X(h.geom) AS x, ST_Y(h.geom) AS y,
               h.building_area_m2, h.homes_in_building, h.uprns_in_building
        FROM src.home h WHERE h.uprn = %s""""", (uprn,))
    row = cur.fetchone()
    if not row:
        raise ValueError(f"UPRN {uprn} is not a home in the study area")
    return row


def epc_for(cur, h: dict) -> dict:
    """The home's EPC row: synthetic in demo mode (the real table is not queried), else the latest
    real certificate."""
    if synthetic.enabled():
        return synthetic.epc_row(h["uprn"])
    cur.execute("SELECT * FROM src.epc_certificate WHERE certificate_number = %s", (h["certificate_number"],))
    return cur.fetchone()


def _dataset_cite(ev: Evidence, cur, dataset: str) -> str:
    cur.execute("SELECT * FROM src.dataset WHERE dataset = %s", (dataset,))
    d = cur.fetchone()
    return ev.cite(f"DS:{dataset}@{d['retrieved']}", {
        "source": d["publisher"], "url": d["source_url"], "licence": d["licence"],
        "features_in_study_area": d["n_features"]})


def _uprn_cite(ev: Evidence, h: dict) -> str:
    return ev.cite(f"UPRN:{h['uprn']}", {"source": "OS Open UPRN", "x": round(h["x"], 1), "y": round(h["y"], 1),
                                         "srid": 27700})


def _epc_cite(ev: Evidence, cert: dict) -> str:
    if synthetic.is_synthetic_cert(cert["certificate_number"]):
        return ev.cite(f"EPC:{cert['certificate_number']}", {
            "source": f"{synthetic.LABEL} (public demo mode); not a real certificate",
            "registration_date": str(cert["registration_date"]), "schema": cert["schema_type"]})
    return ev.cite(f"EPC:{cert['certificate_number']}", {
        "source": "MHCLG EPC register", "registration_date": str(cert["registration_date"]),
        "schema": cert["schema_type"],
        "url": "https://find-energy-certificate.service.gov.uk/energy-certificate/" + cert["certificate_number"]})


# --------------------------------------------------------------------------- tools

def search_homes(street: str | None = None, query: str | None = None, limit: int = 50) -> dict:
    """Find homes (UPRNs with an EPC) by street name and/or free-text address fragment."""
    ev = Evidence()
    if synthetic.enabled():
        if query:
            raise ValueError("address search is off in synthetic EPC demo mode")
        sql, args = "SELECT uprn, NULL AS address, NULL AS postcode, NULL AS certificate_number FROM src.home WHERE true", []
        order = " ORDER BY street, uprn LIMIT %s"
    else:
        sql, args = "SELECT uprn, address, postcode, certificate_number FROM src.home WHERE true", []
        order = " ORDER BY street, NULLIF(regexp_replace(address, '\\D.*$', ''), '')::int NULLS LAST, address LIMIT %s"
    if street:
        sql += " AND street = upper(%s)"
        args.append(street.strip())
    if query:
        sql += " AND address ILIKE %s"
        args.append(f"%{query.strip()}%")
    count_sql, count_args = f"SELECT count(*) AS n FROM ({sql}) q", list(args)
    sql += order
    args.append(limit)
    with _conn() as c, c.cursor() as cur:
        cur.execute(count_sql, count_args)
        total = cur.fetchone()["n"]
        cur.execute(sql, args)
        rows = cur.fetchall()
    homes = []
    for r in rows:
        u = ev.cite(f"UPRN:{r['uprn']}", {"source": "OS Open UPRN"})
        if synthetic.enabled():
            e = _epc_cite(ev, synthetic.epc_row(r["uprn"]))
        else:
            e = ev.cite(f"EPC:{r['certificate_number']}", {"source": "MHCLG EPC register"})
        homes.append({"uprn": r["uprn"], "address": r["address"], "postcode": r["postcode"], "cite": [u, e]})
    out = {"count": len(homes), "total": total, "truncated": total > len(homes), "homes": homes}
    if out["truncated"]:
        out["note"] = (f"Showing {len(homes)} of {total} homes. For homes on a street with a given "
                       "constraint, use homes_with_constraint, which covers every home on the street.")
    return ev.out(out)


def get_home_profile(uprn: int) -> dict:
    """Building and energy facts for one home from its latest EPC and OS data."""
    ev = Evidence()
    with _conn() as c, c.cursor() as cur:
        h = _home(cur, uprn)
        e = epc_for(cur, h)
    u, epc = _uprn_cite(ev, h), _epc_cite(ev, e)
    if h["address"]:
        ev.fact(f"Address: {h['address']}, {h['postcode']}", epc, u)
    ev.fact(f"EPC band {e['band']} (SAP {e['rating']}), registered {e['registration_date']}", epc)
    for label, col in [("Dwelling type", "dwelling_type"), ("Total floor area (m2)", "floor_area_m2"),
                       ("Construction age band (RdSAP code)", "age_band"), ("Walls", "walls"),
                       ("Roof", "roof"), ("Floor", "floor"), ("Main heating", "main_heating"),
                       ("Hot water", "hot_water"), ("Windows", "windows")]:
        if e[col] is not None:
            ev.fact(f"{label}: {e[col]}", epc)
    result = {"uprn": uprn, "address": h["address"], "postcode": h["postcode"], "street": h["street"],
              "easting": round(h["x"], 1), "northing": round(h["y"], 1),
              "epc": {k: (str(e[k]) if e[k] is not None else None) for k in
                      ("certificate_number", "band", "rating", "registration_date", "dwelling_type",
                       "floor_area_m2", "age_band", "walls", "roof", "main_heating")}}
    if h["building_id"]:
        b = ev.cite(f"OSB:{h['building_id']}", {"source": "OS Open Map Local (Building)"})
        result["building"] = {"os_building_id": h["building_id"], "footprint_m2": round(h["building_area_m2"]),
                              "homes_with_epc_in_footprint": h["homes_in_building"],
                              "os_uprns_in_footprint": h["uprns_in_building"]}
        ev.fact(f"OS building footprint {round(h['building_area_m2'])} m2 shared by "
                f"{h['uprns_in_building']} OS UPRNs, {h['homes_in_building']} with an EPC (OS Open Map Local merges terraces)", b, u)
    return ev.out(result)


def get_planning_constraints(uprn: int) -> dict:
    """Conservation area, Article 4, listed building and flood zone status at the home's UPRN point.

    Each polygon category is 'applies' (with record ids) or 'none_found' (citing the dataset
    checked), from the UPRN point. Near an edge: the UPRN point is within NEAR_BOUNDARY_M of the designation's edge,
    so it is reported as "on the boundary - check" with the distance and the side the data puts it on,
    never as a clean in/out (RULE:NEAR-BOUNDARY). The note ADDS to the result, never replaces it.
    CA/A4: status applies / none_found from the UPRN point (`records` = every designation containing
    it); each designation whose edge is near, on either side, is also in `near_boundary` (id,
    distance_m, side). Flood: the status and zone always come from the
    EA records at the point; a near edge of the dissolved Zone 2 / Zone 3 extents ADDS `edges`,
    `near_boundary` (the records forming that edge) and a summary such as
    "Flood Zone 3 (4.0 m inside the Zone 2 edge - check)". Listed status is
    matched by address/polygon, not by boundary distance, so it has no near_boundary state.
    """
    ev = Evidence()
    out: dict[str, Any] = {}
    x_m = NEAR_BOUNDARY_M
    with _conn() as c, c.cursor() as cur:
        h = _home(cur, uprn)
        u = _uprn_cite(ev, h)
        pt = "(SELECT geom FROM src.os_uprn WHERE uprn = %(u)s)"
        edge = (f"ST_Intersects(geom, {pt}) AS inside, ST_Distance(ST_Boundary(geom), {pt}) AS edge_m")

        def where(r):
            return f"{r['edge_m']:.1f} m {'inside' if r['inside'] else 'outside'} its edge"

        def near_entry(cid, r, **extra):
            return {"id": cid, "name": r["name"], "distance_m": round(r["edge_m"], 1),
                    "side": "inside" if r["inside"] else "outside", **extra}

        cur.execute(f"SELECT entity, reference, name, designation_date, document_url, {edge} "
                    f"FROM src.conservation_area WHERE ST_DWithin(geom, {pt}, %(x)s) ORDER BY entity",
                    {"u": uprn, "x": x_m})
        rows = cur.fetchall()
        inside = [r for r in rows if r["inside"]]
        near = [r for r in rows if r["edge_m"] <= x_m]
        ca = out["conservation_area"] = {"status": "applies" if inside else "none_found"}
        if inside:
            ca["records"] = []
        else:
            ca["checked"] = ds = _dataset_cite(ev, cur, "conservation-area")
        for r in inside + [r for r in near if not r["inside"]]:
            cid = ev.cite(f"CA:{r['entity']}", {
                "source": "planning.data.gov.uk conservation-area", "name": r["name"],
                "lpa_reference": r["reference"], "designated": str(r["designation_date"]),
                "url": f"https://www.planning.data.gov.uk/entity/{r['entity']}",
                "document_url": r["document_url"]})
            if r["inside"]:
                ca["records"].append({"id": cid, "name": r["name"]})
            if r in near:
                ca.setdefault("near_boundary", []).append(near_entry(cid, r))
                head = (f"In the {r['name']} Conservation Area in the data" if r["inside"] else
                        f"Not in the {r['name']} Conservation Area in the data")
                ev.fact(f"{head}, on the boundary - check: {where(r)}",
                        cid, *([ca["checked"]] if "checked" in ca else []), u, ev.rule("NEAR-BOUNDARY"))
            else:
                ev.fact(f"In the {r['name']} Conservation Area (designated {r['designation_date']})", cid, u)
        if not inside and not near:
            ev.fact("No conservation area found at this location in the dataset checked", ds, u)

        cur.execute(f"SELECT entity, reference, name, start_date, pd_rights, {edge} "
                    f"FROM src.article4_area WHERE ST_DWithin(geom, {pt}, %(x)s) ORDER BY entity",
                    {"u": uprn, "x": x_m})
        rows = cur.fetchall()
        inside = [r for r in rows if r["inside"]]
        near = [r for r in rows if r["edge_m"] <= x_m]
        a4 = out["article_4"] = {"status": "applies" if inside else "none_found"}
        if inside:
            a4["records"] = []
        else:
            a4["checked"] = ds = _dataset_cite(ev, cur, "article-4-direction-area")
        for r in inside + [r for r in near if not r["inside"]]:
            cid = ev.cite(f"A4:{r['entity']}", {
                "source": "planning.data.gov.uk article-4-direction-area", "name": r["name"],
                "lpa_reference": r["reference"], "start_date": str(r["start_date"]),
                "url": f"https://www.planning.data.gov.uk/entity/{r['entity']}"})
            cur.execute("SELECT reference, entity, name FROM src.pd_right WHERE reference = ANY(%s) "
                        "ORDER BY reference", (r["pd_rights"],))
            rights = []
            for p in cur.fetchall():
                pid = ev.cite(f"PDR:{p['reference']}", {
                    "source": "planning.data.gov.uk permitted-development-right", "name": p["name"],
                    "url": f"https://www.planning.data.gov.uk/entity/{p['entity']}"})
                rights.append({"code": p["reference"], "name": p["name"], "id": pid})
            relevant = bool(RETROFIT_PD_CODES & {x["code"] for x in rights})
            removes = "; ".join(f"{x['code']} {x['name']}" for x in rights)
            if r["inside"]:
                a4["records"].append({"id": cid, "name": r["name"], "rights_removed": rights,
                                      "relevant_to_retrofit": relevant})
            if r in near:
                a4.setdefault("near_boundary", []).append(
                    near_entry(cid, r, rights_removed=rights, relevant_to_retrofit=relevant))
                head = (f"Covered by {r['name']} in the data" if r["inside"] else
                        f"Not covered by {r['name']} in the data")
                ev.fact(f"{head}, on the boundary - check: {where(r)}; where it applies, it removes "
                        f"permitted development rights: {removes}",
                        cid, *[x["id"] for x in rights], *([a4["checked"]] if "checked" in a4 else []), u,
                        ev.rule("NEAR-BOUNDARY"))
            else:
                ev.fact(f"Covered by {r['name']}, which removes permitted development rights: {removes}",
                        cid, *[x["id"] for x in rights], u)
            if not relevant:
                ev.fact(f"{r['name']} does not control heat pumps, solar panels or wall insulation, so it "
                        "is not used in retrofit verdicts", cid, *[x["id"] for x in rights],
                        ev.rule("ART4-SCOPE"))
        if not inside and not near:
            ev.fact("No Article 4 direction area found at this location in the dataset checked", ds, u)

        # Listed: precomputed matches (see sql/schema.sql: point_in_polygon / address_range).
        cur.execute(f"""
            SELECT l.list_entry, l.name, l.grade, l.list_date, l.hyperlink, m.method, m.detail
            FROM src.listed_home_match m JOIN src.listed_building l USING (list_entry)
            WHERE m.uprn = %(u)s ORDER BY l.list_entry""", {"u": uprn})
        hits = cur.fetchall()
        cur.execute(f"""
            SELECT list_entry, name, grade, list_date, hyperlink, ST_Distance(geom_point, {pt}) AS dist_m
            FROM src.listed_building
            WHERE ST_DWithin(geom_point, {pt}, %(near)s)
              AND list_entry NOT IN (SELECT list_entry FROM src.listed_home_match WHERE uprn = %(u)s)
            ORDER BY dist_m""", {"u": uprn, "near": LISTED_NEARBY_M})
        near = cur.fetchall()

        def lb(r):
            return ev.cite(f"NHLE:{r['list_entry']}", {
                "source": "Historic England NHLE", "name": r["name"], "grade": r["grade"],
                "listed": str(r["list_date"]), "url": r["hyperlink"]})

        if hits:
            out["listed_building"] = {"status": "applies", "records": []}
            for r in hits:
                cid = lb(r)
                out["listed_building"]["records"].append(
                    {"id": cid, "name": r["name"], "grade": r["grade"], "match_method": r["method"]})
                ev.fact(f"Listed Grade {r['grade']}: NHLE entry {r['list_entry']} '{r['name']}' "
                        f"(matched by {r['method']}: {r['detail']})", cid, u)
        else:
            ds = _dataset_cite(ev, cur, "listed-building")
            out["listed_building"] = {"status": "none_found", "checked": ds}
            ev.fact("No listed building entry matched this home in the dataset checked", ds, u)
        if near:
            out["listed_buildings_nearby"] = []
            for r in near:
                cid = lb(r)
                out["listed_buildings_nearby"].append(
                    {"id": cid, "name": r["name"], "grade": r["grade"], "distance_m": round(r["dist_m"], 1)})
                ev.fact(f"Listed building '{r['name']}' (Grade {r['grade']}) is recorded {r['dist_m']:.0f} m away; "
                        "works visible from it may affect its setting", cid, u)

        # Flood: in/out and zone from the EA records at the point; near-boundary from the dissolved
        # zone extents (src.flood_extent), because EA records are tiles whose edges can be seams.
        cur.execute(f"SELECT zone, {edge} FROM src.flood_extent", {"u": uprn})
        ext = {r["zone"]: r for r in cur.fetchall()}

        def fz_cite(r):
            return ev.cite(f"FZ:{r['id']}", {
                "source": "Environment Agency Flood Map for Planning (Rivers and Sea)",
                "flood_zone": r["flood_zone"], "flood_source": r["flood_source"], "origin": r["origin"]})

        # The zone is always the one the EA records give at the point. A near edge ADDS a check note
        # (RULE:NEAR-BOUNDARY); it never replaces the zone. Every extent edge within x_m is reported:
        # "FZ2" = the Zone 2 extent (which includes Zone 3), "FZ3" = the Zone 3 extent.
        edges = [{"edge": z, "distance_m": round(ext[z]["edge_m"], 1),
                  "side": "inside" if ext[z]["inside"] else "outside"}
                 for z in ("FZ2", "FZ3") if z in ext and ext[z]["edge_m"] <= x_m]
        cur.execute(f"SELECT id, flood_zone, flood_source, origin FROM src.flood_zone "
                    f"WHERE ST_Intersects(geom, {pt}) ORDER BY flood_zone DESC, id", {"u": uprn})
        rows = cur.fetchall()
        if rows:
            top = rows[0]["flood_zone"]
            recs = [{"id": fz_cite(r), "zone": r["flood_zone"]} for r in rows]
            fz = {"status": "applies", "zone": top, "records": recs}
            zone_cites, zone_n = [x["id"] for x in recs if x["zone"] == top], top[-1]
        else:
            ds = _dataset_cite(ev, cur, "flood-zone")
            fz = {"status": "none_found", "zone": "1 (not in Flood Zone 2 or 3)", "checked": ds}
            zone_cites, zone_n = [ds], "1"
        if edges:
            # cite the records forming the near edge (any record at the Zone 2 edge, Zone 3 records otherwise)
            z = "FZ2" if any(e["edge"] == "FZ2" for e in edges) else "FZ3"
            cur.execute(f"SELECT id, flood_zone, flood_source, origin FROM src.flood_zone "
                        f"WHERE ST_DWithin(geom, {pt}, %(x)s) AND (%(z)s = 'FZ2' OR flood_zone = 'FZ3') "
                        f"ORDER BY flood_zone DESC, id", {"u": uprn, "x": x_m, "z": z})
            near = [{"id": fz_cite(r), "zone": r["flood_zone"]} for r in cur.fetchall()]
            note = "; ".join(f"{e['distance_m']:.1f} m {e['side']} the Zone {e['edge'][-1]} edge" for e in edges)
            fz.update({"near_boundary": near, "edges": edges, "summary": f"Flood Zone {zone_n} ({note} - check)"})
            head = (f"In Environment Agency Flood Zone {zone_n} ({rows[0]['flood_source']}) in the data" if rows
                    else "Environment Agency Flood Zone 1 in the data (not in Flood Zone 2 or 3)")
            ev.fact(f"{head}, on the boundary - check: {note}",
                    *dict.fromkeys(zone_cites + [r["id"] for r in near]), u, ev.rule("NEAR-BOUNDARY"))
        elif rows:
            fz["summary"] = f"Flood Zone {zone_n}"
            ev.fact(f"In Environment Agency Flood Zone {zone_n} ({rows[0]['flood_source']})", *zone_cites, u)
        else:
            fz["summary"] = "Flood Zone 1"
            ev.fact("Not in Environment Agency Flood Zone 2 or 3 in the dataset checked", *zone_cites, u)
        out["flood_zone"] = fz
    return ev.out(out)


CONSTRAINT_KINDS = ("listed_building", "flood_zone", "conservation_area", "article_4")
_KIND_LABEL = {"listed_building": "listed building", "flood_zone": "flood zone",
               "conservation_area": "conservation area", "article_4": "Article 4 direction"}


def homes_with_constraint(street: str, constraint: str) -> dict:
    """Every home on a study street where a constraint applies, with no result cap.

    Each home's status is exactly what get_planning_constraints gives for it, so the same rules hold:
    status from the UPRN point and listed matches as precomputed. A home whose point is within
    NEAR_BOUNDARY_M of an edge is listed under `on_boundary`, with its own check note and `check_ids`,
    whether or not the constraint applies at its point (RULE:NEAR-BOUNDARY). It is never stated
    as a clean in/out. Homes where it does not apply are counted, citing the dataset checked.
    Each UPRN appears once (`applies[].uprns`, or "all" for the whole street), so the output stays under
    the agent's tool-output cap on every study street.
    """
    if constraint not in CONSTRAINT_KINDS:
        raise ValueError(f"constraint must be one of {', '.join(CONSTRAINT_KINDS)}")
    with _conn() as c, c.cursor() as cur:
        cur.execute("SELECT uprn FROM src.home WHERE street = upper(%s) ORDER BY uprn", (street.strip(),))
        uprns = [r["uprn"] for r in cur.fetchall()]
    if not uprns:
        raise ValueError(f"no homes on {street!r} in the study area; study streets: "
                         + ", ".join(s.title() for s in STUDY_STREETS))
    ev = Evidence()
    label = _KIND_LABEL[constraint]
    applies: dict[str, dict] = {}
    on_boundary, none_found, checked = [], [], set()
    for u in uprns:
        k = get_planning_constraints(u)
        v = k["result"][constraint]
        uid = f"UPRN:{u}"
        if v["status"] == "applies":
            for r in v["records"]:
                rec = applies.setdefault(r["id"], {"id": r["id"], "name": r.get("name") or r.get("zone"),
                                                   "uprns": []})
                if u not in rec["uprns"]:
                    rec["uprns"].append(u)
                ev.cite(r["id"], k["citations"][r["id"]])
        else:
            none_found.append(u)
            if v.get("checked"):
                checked.add(ev.cite(v["checked"], k["citations"][v["checked"]]))
        ev.cite(uid, {"source": "OS Open UPRN"})
        if near_ids := grounding.near_boundary_ids([{"result": {constraint: v}}]):
            on_boundary.append({"uprn": u, "status": v["status"], "check_ids": sorted(near_ids)})
            for cid in near_ids:
                ev.cite(cid, k["citations"][cid])
            for f in k["facts"]:   # the home's own check note, as get_planning_constraints words it
                if "on the boundary" in f["claim"] and set(f["cite"]) & near_ids:
                    for cid in f["cite"]:
                        ev.cite(cid, k["citations"][cid])
                    ev.fact(f"UPRN {u}: {f['claim']}", *f["cite"])
    street_name = street.strip().title()
    for rec in applies.values():
        n = len(rec["uprns"])
        if n == len(uprns):   # the whole street: no list (keeps the output under the size cap)
            rec["uprns"] = "all"
        rec["count"] = n
        ev.fact(f"{label.capitalize()} {rec['name']} applies at the point of "
                + (f"all {n} homes on {street_name}" if n == len(uprns) else
                   f"{n} of the {len(uprns)} homes on {street_name} (UPRNs in `applies`)"), rec["id"])
    if none_found:
        ev.fact(f"No {label} found at the point of the other {len(none_found)} homes on {street_name} in the "
                "dataset checked", *(sorted(checked) or [f"UPRN:{none_found[0]}"]))
    return ev.out({"street": street.strip().upper(), "constraint": constraint, "homes_on_street": len(uprns),
                   "applies": list(applies.values()), "on_boundary": on_boundary,
                   "not_found_count": len(none_found)})


# --------------------------------------------------------------------------- assessments

def _profile_and_constraints(uprn: int) -> tuple[dict, dict, Evidence]:
    p, k = get_home_profile(uprn), get_planning_constraints(uprn)
    ev = Evidence()
    ev.citations.update(p["citations"])
    excluded = {r["id"] for r in k["result"].get("article_4", {}).get("records", [])
                if not r["relevant_to_retrofit"]}
    ev.citations.update({cid: m for cid, m in k["citations"].items()
                         if cid not in excluded and cid != "RULE:ART4-SCOPE"})
    return p, k, ev


def _ids(k: dict, key: str) -> list[str]:
    """Clear hits: records at the point whose edge is not near (near ones are handled by _near)."""
    near = set(_near(k, key))
    return [r["id"] for r in k["result"].get(key, {}).get("records", []) if r["id"] not in near]


def _near(k: dict, key: str) -> list[str]:
    """Ids of designations whose edge is within NEAR_BOUNDARY_M (status near_boundary entries)."""
    return [r["id"] for r in k["result"].get(key, {}).get("near_boundary", [])]


def _boundary_check(k: dict) -> list[str]:
    return [key for key in ("conservation_area", "article_4", "flood_zone") if _near(k, key)]


def _near_fact(ev: Evidence, k: dict, ids: list[str], text: str, *rules: str) -> None:
    """Assessment fact for a designation that may apply (home on its boundary): stated as a check,
    and the verdict assumes it applies (conservative)."""
    ev.fact(f"On the boundary - check: {text}; this assessment assumes it may apply", *ids,
            ev.rule("NEAR-BOUNDARY"), *[ev.rule(r) for r in rules])


def _a4_removes(k: dict, code: str, near: bool = False) -> list[str]:
    ids = []
    near_ids = set(_near(k, "article_4"))
    for r in k["result"].get("article_4", {}).get("near_boundary" if near else "records", []):
        if not r["relevant_to_retrofit"] or (not near and r["id"] in near_ids):
            continue
        for right in r["rights_removed"]:
            if right["code"] == code:
                ids += [r["id"], right["id"]]
    return ids


def assess_heat_pump(uprn: int) -> dict:
    """Air source heat pump suitability (heuristic) plus the planning constraints that bear on it."""
    p, k, ev = _profile_and_constraints(uprn)
    e = p["result"]["epc"]
    epc = f"EPC:{e['certificate_number']}"
    heating = (e["main_heating"] or "").lower()
    dtype = (e["dwelling_type"] or "").lower()
    walls = (e["walls"] or "").lower()
    verdict = "good"
    if "heat pump" in heating:
        verdict = "already_installed"
        ev.fact(f"EPC records the main heating as '{e['main_heating']}'", epc)
    else:
        if e["main_heating"]:
            ev.fact(f"Current main heating: {e['main_heating']}", epc)
        if "flat" in dtype or "maisonette" in dtype:
            verdict = "possible"
            ev.fact(f"Dwelling is a {e['dwelling_type']}: outdoor unit siting needs checking", epc, ev.rule("HP-FLAT"))
        if "no insulation" in walls or "as built" in walls:
            verdict = "possible" if verdict == "good" else verdict
            ev.fact(f"Walls are '{e['walls']}': plan fabric/emitter upgrades with the heat pump", epc,
                    ev.rule("HP-FABRIC"))
        if lb := _ids(k, "listed_building"):
            verdict = "constrained"
            ev.fact("Listed building: installation needs listed building consent", *lb, ev.rule("LBC"))
        if a4 := _a4_removes(k, "14G"):
            verdict = "constrained"
            ev.fact("An Article 4 direction removes PD rights for air source heat pumps here", *a4, ev.rule("ART4"))
        elif a4n := _a4_removes(k, "14G", near=True):
            verdict = "constrained"
            _near_fact(ev, k, a4n, "an Article 4 direction that removes PD rights for air source heat pumps",
                       "ART4")
        # Only Part 14 Class G matters for a heat pump: say so for every other direction at the point,
        # citing the direction only (never its other rights), so answers don't list them (owner, 2026-12-05).
        near_a4 = set(_near(k, "article_4"))
        for r in k["result"].get("article_4", {}).get("records", []):
            if r["relevant_to_retrofit"] and r["id"] not in near_a4 and \
                    "14G" not in {x["code"] for x in r["rights_removed"]}:
                ev.fact(f"{r['name']} does not remove permitted development rights for air source heat pumps "
                        "(Part 14 Class G), so it does not constrain a heat pump", r["id"], ev.rule("ART4-SCOPE"))
    if ca := _ids(k, "conservation_area"):
        ev.fact("Conservation area: heat pump PD conditions are tighter (e.g. siting relative to a highway); "
                "confirm with Oxford City Council", *ca, ev.rule("GPDO-P14"))
    elif can := _near(k, "conservation_area"):
        _near_fact(ev, k, can, "a conservation area, where heat pump PD conditions are tighter", "GPDO-P14")
    if fzn := _near(k, "flood_zone"):
        _near_fact(ev, k, _ids(k, "flood_zone") + [i for i in fzn if i not in _ids(k, "flood_zone")],
                   "a flood zone; mount the outdoor unit above expected flood level", "FLOOD-KIT")
    elif fz := _ids(k, "flood_zone"):
        ev.fact("Flood zone: mount the outdoor unit above expected flood level", *fz, ev.rule("FLOOD-KIT"))
    return ev.out({"uprn": uprn, "measure": "air_source_heat_pump", "suitability": verdict,
                   "boundary_check": _boundary_check(k)})


def assess_solar_pv(uprn: int) -> dict:
    """Rooftop PV estimate from PVGIS (runtime) + roof facts + constraints."""
    p, k, ev = _profile_and_constraints(uprn)
    e = p["result"]["epc"]
    epc = f"EPC:{e['certificate_number']}"
    roof = (e["roof"] or "").lower()
    result: dict[str, Any] = {"uprn": uprn, "measure": "solar_pv", "boundary_check": _boundary_check(k)}
    if "another dwelling above" in roof or "other premises above" in roof:
        ev.fact(f"EPC roof: '{e['roof']}' - no roof of its own", epc, ev.rule("PV-NOROOF"))
        result["suitability"] = "no_own_roof"
        return ev.out(result)
    b = p["result"].get("building")
    if not b:
        result["suitability"] = "unknown"
        ev.fact("No OS building footprint matched this UPRN, so roof area cannot be estimated",
                f"UPRN:{uprn}")
        return ev.out(result)
    share = b["footprint_m2"] / max(b["os_uprns_in_footprint"], 1)
    dtype = (e["dwelling_type"] or "").lower()
    if "house" in dtype and e["floor_area_m2"]:
        share = min(share, float(e["floor_area_m2"]) / 2)  # assume two storeys
    kwp = round(min(4.0, share * 0.4 * 0.2), 1)
    if kwp < 1.0:
        result.update(suitability="poor", estimated_kwp=kwp)
        ev.fact(f"Estimated usable roof supports only ~{kwp} kWp", f"OSB:{b['os_building_id']}", epc,
                ev.rule("PV-ROOF"))
        return ev.out(result)
    with _conn() as c, c.cursor() as cur:
        h = _home(cur, uprn)
    south = pvgis.pvcalc(h["x"], h["y"], kwp, aspect=0)
    east = pvgis.pvcalc(h["x"], h["y"], kwp, aspect=-90)
    for r in (south, east):
        ev.cite(r["id"], {"source": "PVGIS (EU JRC) PVcalc, 1 kWp at the 100 m grid cell centre",
                          "request": r["request"], "kwh_per_kwp": r["kwh_per_kwp"], "url": r["url"],
                          "radiation_db": r["radiation_db"]})
    result.update(estimated_kwp=kwp, annual_kwh_south=south["annual_kwh"], annual_kwh_east=east["annual_kwh"])
    ev.fact(f"~{kwp} kWp system: about {east['annual_kwh']}-{south['annual_kwh']} kWh/year "
            "(east- to south-facing; roof orientation unknown)",
            south["id"], east["id"], f"OSB:{b['os_building_id']}", epc, ev.rule("PV-ROOF"))
    verdict = "good"
    if a4 := _a4_removes(k, "14A"):
        verdict = "needs_planning_permission"
        ev.fact("An Article 4 direction removes PD rights for solar on dwellings here, so panels need "
                "a planning application", *a4, ev.rule("ART4"))
    elif a4n := _a4_removes(k, "14A", near=True):
        verdict = "needs_planning_permission"
        _near_fact(ev, k, a4n, "an Article 4 direction that removes PD rights for solar on dwellings "
                   "(panels would need a planning application)", "ART4")
    if lb := _ids(k, "listed_building"):
        verdict = "constrained"
        ev.fact("Listed building: panels need listed building consent", *lb, ev.rule("LBC"))
    if ca := _ids(k, "conservation_area"):
        ev.fact("Conservation area: permitted development for solar (Part 14 Class A) excludes panels on a "
                "wall fronting a highway; confirm with Oxford City Council", *ca, ev.rule("GPDO-P14"))
    elif can := _near(k, "conservation_area"):
        _near_fact(ev, k, can, "a conservation area, where permitted development for solar (Part 14 Class A) "
                   "excludes panels on a wall fronting a highway", "GPDO-P14")
    if fzn := _near(k, "flood_zone"):
        _near_fact(ev, k, _ids(k, "flood_zone") + [i for i in fzn if i not in _ids(k, "flood_zone")],
                   "a flood zone; put inverter/battery above expected flood level", "FLOOD-KIT")
    elif fz := _ids(k, "flood_zone"):
        ev.fact("Flood zone: put inverter/battery above expected flood level", *fz, ev.rule("FLOOD-KIT"))
    result["suitability"] = verdict
    return ev.out(result)


def _wall_kind(walls: str) -> str:
    w = walls.lower()
    if "cavity" in w and ("filled" in w or "insulated" in w and "no insulation" not in w):
        return "insulated"
    if re.search(r"(?<!no )insulat", w) and "no insulation" not in w and "partial" not in w:
        return "insulated"
    if "cavity" in w:
        return "cavity_unfilled"
    if "solid" in w or "sandstone" in w or "limestone" in w or "granite" in w:
        return "solid_uninsulated"
    return "other"


def assess_wall_insulation(uprn: int) -> dict:
    """Wall insulation options from EPC wall description + planning constraints."""
    p, k, ev = _profile_and_constraints(uprn)
    e = p["result"]["epc"]
    epc = f"EPC:{e['certificate_number']}"
    if not e["walls"]:
        ev.fact("EPC has no wall description", epc)
        return ev.out({"uprn": uprn, "measure": "wall_insulation", "suitability": "unknown",
                       "boundary_check": _boundary_check(k)})
    kind = _wall_kind(e["walls"])
    ev.fact(f"EPC walls: '{e['walls']}'", epc)
    result: dict[str, Any] = {"uprn": uprn, "measure": "wall_insulation", "wall_type": kind,
                              "boundary_check": _boundary_check(k)}
    if kind == "insulated":
        result["suitability"] = "already_insulated"
    elif kind == "cavity_unfilled":
        result["suitability"] = "good"
        result["options"] = ["cavity_wall_insulation"]
        ev.fact("Unfilled cavity: cavity wall insulation is the usual option", epc, ev.rule("WALL-CAVITY"))
    elif kind == "solid_uninsulated":
        result["suitability"] = "possible"
        result["options"] = ["internal_wall_insulation", "external_wall_insulation"]
        ev.fact("Solid uninsulated walls: internal or external wall insulation", epc, ev.rule("WALL-SOLID"))
        ewi_blockers = []
        if ca := _ids(k, "conservation_area"):
            ewi_blockers += ca
            ev.fact("Conservation area: external cladding is not permitted development, so EWI needs "
                    "planning permission", *ca, ev.rule("GPDO-P1"))
        elif can := _near(k, "conservation_area"):
            ewi_blockers += can
            _near_fact(ev, k, can, "a conservation area, where external cladding is not permitted "
                       "development (EWI would need planning permission)", "GPDO-P1")
        if a4 := _a4_removes(k, "1A"):
            ewi_blockers += a4
            ev.fact("Article 4 direction removes Class 1A alterations, so external changes need planning "
                    "permission", *a4, ev.rule("ART4"))
        elif a4n := _a4_removes(k, "1A", near=True):
            ewi_blockers += a4n
            _near_fact(ev, k, a4n, "an Article 4 direction that removes Class 1A alterations (external "
                       "changes would need planning permission)", "ART4")
        if ewi_blockers:
            result["external_wall_insulation"] = "needs_planning_permission"
            result["options"] = ["internal_wall_insulation", "external_wall_insulation (planning permission)"]
    else:
        result["suitability"] = "unknown"
    if (lb := _ids(k, "listed_building")) and result["suitability"] != "already_insulated":
        result["suitability"] = "constrained"
        result["listed_building_consent"] = "required_where_works_affect_character"
        names = ", ".join(f"[{i}]" for i in lb)
        if kind == "solid_uninsulated":
            ewi = ("planning permission + listed building consent"
                   if result.get("external_wall_insulation") else "listed building consent")
            result["internal_wall_insulation"] = "needs_listed_building_consent"
            result["external_wall_insulation"] = ("needs_planning_permission_and_listed_building_consent"
                                                  if result.get("external_wall_insulation") else
                                                  "needs_listed_building_consent")
            result["options"] = ["internal_wall_insulation (listed building consent)",
                                 f"external_wall_insulation ({ewi})"]
            ev.fact(f"Listed building {names}: internal wall insulation also needs listed building consent "
                    "where it affects the building's character (e.g. plaster, joinery, cornices), as does "
                    "external insulation", *lb, ev.rule("LBC"))
        else:
            result["options"] = [f"{o} (listed building consent)" for o in result.get("options", [])]
            ev.fact(f"Listed building {names}: wall insulation needs listed building consent where it "
                    "affects the building's character", *lb, ev.rule("LBC"))
    return ev.out(result)


# --------------------------------------------------------------------------- tool registry (for the LLM)

TOOLS = {
    "search_homes": search_homes,
    "homes_with_constraint": homes_with_constraint,
    "get_home_profile": get_home_profile,
    "get_planning_constraints": get_planning_constraints,
    "assess_heat_pump": assess_heat_pump,
    "assess_solar_pv": assess_solar_pv,
    "assess_wall_insulation": assess_wall_insulation,
}

_UPRN = {"type": "object", "properties": {"uprn": {"type": "integer", "description": "12-digit OS UPRN",
                                                   "minimum": 1, "maximum": 999_999_999_999}},
         "required": ["uprn"], "additionalProperties": False}
TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "search_homes",
        "description": "List homes in the study area (Jericho and Osney Town, Oxford) on a street. Returns UPRNs "
                       "only (no addresses), at most `limit`; `truncated` says when there are more.",
        "parameters": {"type": "object", "properties": {
            "street": {"type": "string", "description": "Street name, e.g. 'Cardigan Street'"},
            "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 50}},
            "required": ["street"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "homes_with_constraint",
        "description": "Every home on a study street where a constraint applies (listed building, flood zone, "
                       "conservation area or Article 4), with record ids, plus homes on its boundary. Covers "
                       "the whole street (no result cap). Use it for street questions about a constraint.",
        "parameters": {"type": "object", "properties": {
            "street": {"type": "string", "description": "Street name, e.g. 'Walton Street'"},
            "constraint": {"type": "string", "enum": list(CONSTRAINT_KINDS)}},
            "required": ["street", "constraint"], "additionalProperties": False}}},
    {"type": "function", "function": {
        "name": "get_home_profile", "description": "EPC and building facts for one home.",
        "parameters": _UPRN}},
    {"type": "function", "function": {
        "name": "get_planning_constraints",
        "description": "Conservation area, Article 4, listed building and flood zone status, each with source record ids.",
        "parameters": _UPRN}},
    {"type": "function", "function": {
        "name": "assess_heat_pump", "description": "Air source heat pump suitability and relevant constraints.",
        "parameters": _UPRN}},
    {"type": "function", "function": {
        "name": "assess_solar_pv", "description": "Rooftop solar PV estimate (PVGIS) and relevant constraints.",
        "parameters": _UPRN}},
    {"type": "function", "function": {
        "name": "assess_wall_insulation", "description": "Wall insulation options and relevant constraints.",
        "parameters": _UPRN}},
]
