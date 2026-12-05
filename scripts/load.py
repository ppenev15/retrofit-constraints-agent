"""Load data/extract/* and data/epc/certs/* into PostGIS (EPSG:27700). Idempotent: rebuilds schema `src`.

Runs as the owner role (ADMIN_DATABASE_URL). After loading it (re)creates the read-only role the app
uses (DATABASE_URL) and grants it SELECT on schema src. `--roles-only` (make db-roles) does just that.
"""
from __future__ import annotations

import csv
import datetime as dt
import glob
import json
import sys

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

from retrofit_agent.listed_match import house_number, matches, parse_entry_addresses, parse_uprns
from retrofit_agent.config import ADMIN_DATABASE_URL, DATABASE_URL, EPC_DIR, EXTRACT, ROOT, study_street_of

OGL = "Open Government Licence v3.0"
G4326 = "ST_Multi(ST_Transform(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326), 27700))"
G27700 = "ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%s), 27700))"


def fc(name: str) -> list[dict]:
    return json.loads((EXTRACT / f"{name}.geojson").read_text())["features"]


def date_or_none(s):
    return s or None


def ms_to_date(ms):
    return (dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=ms)).date() if ms is not None else None


def first_desc(d: dict, key: str) -> str | None:
    v = d.get(key)
    if isinstance(v, list):
        v = v[0] if v else None
    return scalar((v or {}).get("description")) if isinstance(v, dict) else None


def scalar(v):
    """Some SAP schemas wrap numbers as {"value": .., "quantity": ..}."""
    return v.get("value") if isinstance(v, dict) else v


def street_of(address: str) -> str | None:
    return study_street_of(address)


def load(cur: psycopg.Cursor) -> dict[str, int]:
    cur.execute((ROOT / "sql" / "schema.sql").read_text())
    manifest = json.loads((EXTRACT / "manifest.json").read_text())
    n = {}

    # --- OS Open UPRN
    rows = [(int(r["UPRN"]), float(r["X_COORDINATE"]), float(r["Y_COORDINATE"]))
            for r in csv.DictReader(open(EXTRACT / "os_uprn.csv"))]
    with cur.copy("COPY src.os_uprn (uprn, geom) FROM STDIN") as cp:
        for u, x, y in rows:
            cp.write_row((u, f"SRID=27700;POINT({x} {y})"))
    n["os_uprn"] = len(rows)

    # --- OS Open Map Local
    for f in fc("os_buildings"):
        cur.execute(f"INSERT INTO src.os_building VALUES (%s, %s, {G27700})",
                    (f["properties"]["ID"], f["properties"]["FEATCODE"], json.dumps(f["geometry"])))
    for f in fc("os_roads"):
        p = f["properties"]
        cur.execute(f"INSERT INTO src.os_road VALUES (%s, %s, %s, {G27700})",
                    (p["ID"], p["DISTNAME"], p["CLASSIFICA"], json.dumps(f["geometry"])))
    n["os_building"], n["os_road"] = len(fc("os_buildings")), len(fc("os_roads"))

    # --- planning.data.gov.uk
    for f in fc("conservation_area"):
        p = f["properties"]
        cur.execute(f"INSERT INTO src.conservation_area VALUES (%s,%s,%s,%s,%s,%s,{G4326})",
                    (int(p["entity"]), p.get("reference"), p["name"], date_or_none(p.get("designation-date")),
                     p.get("document-url"), p.get("organisation-entity"), json.dumps(f["geometry"])))
    for f in fc("article4_area"):
        p = f["properties"]
        codes = [c for c in (p.get("permitted-development-rights") or "").split(";") if c]
        cur.execute(f"INSERT INTO src.article4_area VALUES (%s,%s,%s,%s,%s,%s,{G4326})",
                    (int(p["entity"]), p.get("reference"), p["name"], date_or_none(p.get("start-date")),
                     p.get("notes"), codes, json.dumps(f["geometry"])))
    for c in json.loads((EXTRACT / "pd_rights.json").read_text()):
        cur.execute("INSERT INTO src.pd_right VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                    (c["reference"], int(c["entity"]), c["name"]))

    # --- Historic England NHLE (points carry Easting/Northing in BNG; polygons as GeoJSON 4326)
    polys = {f["properties"]["ListEntry"]: f["geometry"] for f in fc("listed_polygon")}
    for f in fc("listed_point"):
        p = f["properties"]
        poly = polys.get(p["ListEntry"])
        cur.execute(
            f"""INSERT INTO src.listed_building VALUES (%s,%s,%s,%s,%s,
                    ST_SetSRID(ST_MakePoint(%s,%s),27700),
                    CASE WHEN %s::text IS NULL THEN NULL ELSE {G4326} END)""",
            (p["ListEntry"], p["Name"], p["Grade"], ms_to_date(p.get("ListDate")), p.get("hyperlink"),
             p["Easting"], p["Northing"], json.dumps(poly) if poly else None, json.dumps(poly) if poly else None))
    n["listed_building"] = len(fc("listed_point"))
    for f in fc("listed_outline"):
        p = f["properties"]
        uprns = parse_uprns(p.get("uprns"))
        cur.execute(f"INSERT INTO src.listed_building_outline VALUES (%s,%s,%s,{G4326})",
                    (int(p["entity"]), int(p["listed-building"]), uprns[0] if uprns else None,
                     json.dumps(f["geometry"])))
        if len(uprns) > 1:
            raise SystemExit(f"listed-building-outline {p['entity']}: more than one UPRN; extend the table")
    n["listed_building_outline"] = len(fc("listed_outline"))

    # --- EA flood zones
    for f in fc("flood_zone"):
        p = f["properties"]
        cur.execute(f"INSERT INTO src.flood_zone VALUES (%s,%s,%s,%s,{G4326})",
                    (f["id"], p["flood_zone"], p.get("flood_source"), p.get("origin"), json.dumps(f["geometry"])))
    n["flood_zone"] = len(fc("flood_zone"))
    # display-only wide extract (web map); falls back to the study-bbox records if not fetched
    wide = fc("flood_zone_wide") if (EXTRACT / "flood_zone_wide.geojson").exists() else fc("flood_zone")
    for f in wide:
        p = f["properties"]
        cur.execute(f"INSERT INTO src.flood_zone_wide VALUES (%s,%s,%s,%s,{G4326})",
                    (f["id"], p["flood_zone"], p.get("flood_source"), p.get("origin"), json.dumps(f["geometry"])))
    n["flood_zone_wide"] = len(wide)

    # --- EPC (local only)
    ne = 0
    for path in glob.glob(str(EPC_DIR / "certs" / "*.json")):
        d = json.loads(open(path).read())["data"]
        cn = path.rsplit("/", 1)[-1][:-5]
        addr = ", ".join(filter(None, [d.get(f"address_line_{i}") for i in range(1, 5)]))
        street = street_of(addr)
        if not street or not d.get("uprn"):
            continue
        parts = d.get("sap_building_parts") or [{}]
        cur.execute(
            "INSERT INTO src.epc_certificate VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (cn, int(d["uprn"]), addr, street, d.get("postcode"), d.get("registration_date"),
             d.get("schema_type"), d.get("current_energy_efficiency_band"), scalar(d.get("energy_rating_current")),
             scalar(d.get("dwelling_type")), scalar(d.get("total_floor_area")),
             scalar(parts[0].get("construction_age_band")),
             first_desc(d, "walls"), first_desc(d, "roofs"), first_desc(d, "floors"),
             first_desc(d, "main_heating"), first_desc(d, "hot_water"), first_desc(d, "window"),
             (d.get("sap_energy_source") or {}).get("mains_gas"), json.dumps(d)))
        ne += 1
    n["epc_certificate"] = ne

    # --- precomputed homes (materialised view; read about 10 times per web panel)
    cur.execute("REFRESH MATERIALIZED VIEW src.home")
    cur.execute("ANALYZE src.home")
    cur.execute("REFRESH MATERIALIZED VIEW src.flood_extent")       # near-boundary rule (tools)
    cur.execute("REFRESH MATERIALIZED VIEW src.study_area")         # web map display layers
    cur.execute("REFRESH MATERIALIZED VIEW src.flood_zone_display")

    # --- listed building -> home matches
    cur.execute("""
        INSERT INTO src.listed_home_match
        SELECT DISTINCT h.uprn, l.list_entry, 'point_in_polygon', 'UPRN within 1 m of NHLE polygon', NULL
        FROM src.home h JOIN src.listed_building l
          ON ST_Area(l.geom) > 10 AND ST_DWithin(l.geom, h.geom, 1)""")
    cur.execute("SELECT list_entry, name, geom_point FROM src.listed_building")
    for entry, name, _ in cur.fetchall():
        for nums, street in parse_entry_addresses(name):
            cur.execute("""SELECT h.uprn, h.address FROM src.home h, src.listed_building l
                           WHERE l.list_entry = %s AND h.street = %s AND ST_DWithin(h.geom, l.geom_point, 80)""",
                        (entry, street))
            for uprn, address in cur.fetchall():
                hn = house_number(address, street)
                if hn and matches(nums, hn):
                    cur.execute("INSERT INTO src.listed_home_match VALUES (%s,%s,'address_range',%s,%s) "
                                "ON CONFLICT DO NOTHING",
                                (uprn, entry, f"house number within NHLE entry '{name}'; home within 80 m of NHLE point", hn))
    cur.execute("""
        INSERT INTO src.listed_home_match
        SELECT DISTINCT h.uprn, o.list_entry, 'outline_uprn',
               'UPRN given to an Oxford City Council listed-building outline for this entry', NULL
        FROM src.home h JOIN src.listed_building_outline o USING (uprn)
        JOIN src.listed_building l ON l.list_entry = o.list_entry
        ON CONFLICT DO NOTHING""")
    cur.execute("SELECT count(*) FROM src.listed_home_match")
    n["listed_home_match"] = cur.fetchone()[0]

    # --- provenance
    meta = {
        "conservation-area": ("conservation_area", "planning.data.gov.uk (MHCLG); LPA: Oxford City Council"),
        "article-4-direction-area": ("article4_area", "planning.data.gov.uk (MHCLG); LPA: Oxford City Council"),
        "listed-building": ("listed_point", "Historic England (NHLE)"),
        "listed-building-outline": ("listed_outline", "planning.data.gov.uk (MHCLG); LPA: Oxford City Council"),
        "flood-zone": ("flood_zone", "Environment Agency (Flood Map for Planning, Rivers and Sea)"),
        "permitted-development-right": ("pd_rights", "planning.data.gov.uk (MHCLG)"),
    }
    for ds, (key, pub) in meta.items():
        m = manifest[key]
        cur.execute("INSERT INTO src.dataset VALUES (%s,%s,%s,%s,%s,%s)",
                    (ds, pub, m["source_url"], m["retrieved"], OGL, m["features"]))
    ver = (EXTRACT / "os_uprn_version.txt").read_text().strip().replace("\n", " ")
    for ds, pub, url in [
        ("os-open-uprn", f"Ordnance Survey ({ver})", "https://osdatahub.os.uk/downloads/open/OpenUPRN"),
        ("os-open-map-local", "Ordnance Survey", "https://osdatahub.os.uk/downloads/open/OpenMapLocal"),
    ]:
        cur.execute("INSERT INTO src.dataset VALUES (%s,%s,%s,%s,%s,%s)",
                    (ds, pub, url, dt.date.fromtimestamp((EXTRACT / "os_uprn.csv").stat().st_mtime), OGL, 0))
    cur.execute("INSERT INTO src.dataset VALUES ('epc-domestic','MHCLG Energy Performance of Buildings Register',"
                "'https://get-energy-performance-data.communities.gov.uk',%s,"
                "'OGL v3.0 except address fields (OS/Royal Mail notice)',%s)", (dt.date.today(), ne))
    return n


def ensure_read_only_role(cur: psycopg.Cursor) -> str:
    """Create or update the app's role from DATABASE_URL: LOGIN, no superuser/createdb/createrole,
    read-only transactions by default, USAGE on schema src and SELECT on every table, view and
    materialised view in it. Grants are re-applied because `load` drops and recreates schema src."""
    info = conninfo_to_dict(DATABASE_URL)
    role, password, db = info.get("user"), info.get("password"), info.get("dbname")
    admin = conninfo_to_dict(ADMIN_DATABASE_URL).get("user")
    if not role or role == admin:
        raise SystemExit("DATABASE_URL must name a separate read-only role (not the loader's role)")
    r, d = sql.Identifier(role), sql.Identifier(db)
    cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
    verb = "ALTER" if cur.fetchone() else "CREATE"
    cur.execute(sql.SQL(verb + " ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION "
                        "NOBYPASSRLS PASSWORD {}").format(r, sql.Literal(password)))
    cur.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(r))
    cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(d, r))
    cur.execute(sql.SQL("GRANT USAGE ON SCHEMA src TO {}").format(r))
    cur.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA src TO {}").format(r))
    return role


if __name__ == "__main__":
    with psycopg.connect(ADMIN_DATABASE_URL) as conn, conn.cursor() as cur:
        if "--roles-only" not in sys.argv:
            print(load(cur))
            cur.execute("SELECT count(*), count(building_id) FROM src.home")
            print("homes (with building footprint):", cur.fetchone())
        print("read-only role:", ensure_read_only_role(cur))
