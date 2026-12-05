"""Download planning-constraint layers clipped to the study bbox.

  planning.data.gov.uk : conservation-area, article-4-direction-area,
                         listed-building-outline (Oxford City Council outlines with UPRNs)  (OGL v3)
  Historic England NHLE: listed building points + polygons             (OGL v3)
  Environment Agency   : Flood Map for Planning, Flood Zones 2 and 3   (OGL v3)

Every feature keeps its publisher's record id - that id is what the agent cites.
Outputs GeoJSON (EPSG:4326 as served) + data/extract/manifest.json with URLs and dates.
`fetch_constraints.py listed_outline` (any job names) fetches only those layers and keeps the rest of the manifest.
"""
from __future__ import annotations

import datetime as dt
import json
import sys

import httpx
from pyproj import Transformer

from retrofit_agent.config import BBOX_27700, EXTRACT

UA = {"User-Agent": "retrofit-constraints-agent/0.1 (open-data portfolio project)"}
T = Transformer.from_crs(27700, 4326, always_xy=True)
minlon, minlat = T.transform(BBOX_27700[0], BBOX_27700[1])
maxlon, maxlat = T.transform(BBOX_27700[2], BBOX_27700[3])
BBOX_WKT = (
    f"POLYGON(({minlon} {minlat},{maxlon} {minlat},{maxlon} {maxlat},"
    f"{minlon} {maxlat},{minlon} {minlat}))"
)

PLANNING_DATA = "https://www.planning.data.gov.uk/entity.geojson"
NHLE = (
    "https://services-eu1.arcgis.com/ZOdPfBS3aqqDYPUQ/arcgis/rest/services/"
    "National_Heritage_List_for_England_NHLE_v02_VIEW/FeatureServer/{layer}/query"
)
EA_FZ = (
    "https://environment.data.gov.uk/geoservices/datasets/04532375-a198-476e-985e-0579a0a11b47"
    "/ogc/features/v1/collections/Flood_Zones_2_3_Rivers_and_Sea/items"
)


def planning_data(client: httpx.Client, dataset: str) -> dict:
    feats, offset = [], 0
    while True:
        r = client.get(PLANNING_DATA, params={
            "dataset": dataset, "geometry": BBOX_WKT, "geometry_relation": "intersects",
            "limit": 100, "offset": offset,
        })
        r.raise_for_status()
        page = r.json().get("features", [])
        feats += page
        if len(page) < 100:
            break
        offset += 100
    return {"type": "FeatureCollection", "features": feats}


def nhle(client: httpx.Client, layer: int) -> dict:
    r = client.get(NHLE.format(layer=layer), params={
        "where": "1=1", "geometry": f"{minlon},{minlat},{maxlon},{maxlat}",
        "geometryType": "esriGeometryEnvelope", "inSR": 4326, "spatialRel": "esriSpatialRelIntersects",
        "outFields": "*", "outSR": 4326, "f": "geojson", "resultRecordCount": 2000,
    })
    r.raise_for_status()
    d = r.json()
    assert not d.get("properties", {}).get("exceededTransferLimit"), "NHLE page limit hit"
    return d


def ea_flood(client: httpx.Client, bbox: tuple[float, float, float, float] | None = None) -> dict:
    """EA Flood Zones 2/3 intersecting bbox (WGS84 lon/lat; default: the study bbox)."""
    feats = []
    b = bbox or (minlon, minlat, maxlon, maxlat)
    url, params = EA_FZ, {"f": "json", "bbox": ",".join(map(str, b)), "limit": 500}
    while url:
        r = client.get(url, params=params)
        r.raise_for_status()
        d = r.json()
        feats += d["features"]
        url = next((link["href"] for link in d.get("links", []) if link.get("rel") == "next"), None)
        params = None
    return {"type": "FeatureCollection", "features": feats}


def pd_rights(client: httpx.Client) -> list[dict]:
    """Code list: permitted-development-right reference -> description (non-spatial)."""
    r = client.get("https://www.planning.data.gov.uk/entity.json",
                   params={"dataset": "permitted-development-right", "limit": 500})
    r.raise_for_status()
    return [{"entity": e["entity"], "reference": e["reference"], "name": e["name"]}
            for e in r.json()["entities"]]


def main() -> None:
    EXTRACT.mkdir(parents=True, exist_ok=True)
    today = dt.date.today().isoformat()
    path = EXTRACT / "manifest.json"
    only = set(sys.argv[1:])
    manifest = json.loads(path.read_text()) if only and path.exists() else {}
    jobs = {
        "conservation_area": (lambda c: planning_data(c, "conservation-area"), PLANNING_DATA + "?dataset=conservation-area"),
        "article4_area": (lambda c: planning_data(c, "article-4-direction-area"), PLANNING_DATA + "?dataset=article-4-direction-area"),
        "listed_outline": (lambda c: planning_data(c, "listed-building-outline"),
                           PLANNING_DATA + "?dataset=listed-building-outline"),
        "listed_point": (lambda c: nhle(c, 0), NHLE.format(layer=0)),
        "listed_polygon": (lambda c: nhle(c, 3), NHLE.format(layer=3)),
        "flood_zone": (ea_flood, EA_FZ),
    }
    if unknown := only - set(jobs) - {"pd_rights"}:
        sys.exit(f"unknown layers: {sorted(unknown)}")
    with httpx.Client(headers=UA, timeout=120, follow_redirects=True) as c:
        for name, (fn, url) in jobs.items():
            if only and name not in only:
                continue
            fc = fn(c)
            (EXTRACT / f"{name}.geojson").write_text(json.dumps(fc))
            manifest[name] = {"source_url": url, "retrieved": today, "features": len(fc["features"]),
                              "bbox_wgs84": [minlon, minlat, maxlon, maxlat]}
            print(name, len(fc["features"]))
        if not only or "pd_rights" in only:
            codes = pd_rights(c)
            (EXTRACT / "pd_rights.json").write_text(json.dumps(codes, indent=1))
            manifest["pd_rights"] = {"source_url": "https://www.planning.data.gov.uk/dataset/permitted-development-right",
                                     "retrieved": today, "features": len(codes)}
    path.write_text(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
