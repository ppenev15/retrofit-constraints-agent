"""Clip OS Open Map Local (Building, Road) and OS Open UPRN to the study bbox.

Inputs (downloaded by `make download`, no API key):
  data/raw/os_openmap_local/x/SP_Building.shp, SP_Road.shp
  data/raw/os_open_uprn/osopenuprn_csv.zip
Outputs: data/extract/os_buildings.geojson, os_roads.geojson, os_uprn.csv (EPSG:27700)
"""
from __future__ import annotations

import csv
import io
import zipfile

import pyogrio

from retrofit_agent.config import BBOX_27700, EXTRACT, RAW


def clip_layer(name: str, out: str) -> int:
    src = RAW / "os_openmap_local" / "x" / f"SP_{name}.shp"
    meta, _fids, geoms, fields = pyogrio.raw.read(src, bbox=BBOX_27700, return_fids=True)
    pyogrio.raw.write(
        EXTRACT / out, geometry=geoms, field_data=fields, fields=meta["fields"],
        crs=meta["crs"], geometry_type=meta["geometry_type"], encoding="UTF-8", driver="GeoJSON",
    )
    return len(geoms)


def clip_uprn() -> int:
    minx, miny, maxx, maxy = BBOX_27700
    zpath = RAW / "os_open_uprn" / "osopenuprn_csv.zip"
    n = 0
    with zipfile.ZipFile(zpath) as z:
        name = next(m for m in z.namelist() if m.endswith(".csv"))
        with z.open(name) as fh, open(EXTRACT / "os_uprn.csv", "w", newline="") as out:
            r = csv.reader(io.TextIOWrapper(fh, encoding="utf-8-sig"))
            w = csv.writer(out)
            w.writerow(next(r))
            for row in r:
                x, y = float(row[1]), float(row[2])
                if minx <= x <= maxx and miny <= y <= maxy:
                    w.writerow(row)
                    n += 1
        (EXTRACT / "os_uprn_version.txt").write_text(z.read("versions.txt").decode())
    return n


if __name__ == "__main__":
    EXTRACT.mkdir(parents=True, exist_ok=True)
    print("buildings", clip_layer("Building", "os_buildings.geojson"))
    print("roads", clip_layer("Road", "os_roads.geojson"))
    print("uprns", clip_uprn())
