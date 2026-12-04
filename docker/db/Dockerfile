# syntax=docker/dockerfile:1.7
# PostGIS for this project, plus the OSTN15 grid so EPSG:27700 -> EPSG:4326 uses OSTN15
# (about 0.1 m) instead of the EPSG:1314 Helmert fallback (about 2 m).
# Grid: PROJ-data uk_os, converted from Ordnance Survey's OSTN15_NTv2_OSGBtoETRS.gsb.
# Licence: BSD-2-Clause ("Derived from work by Ordnance Survey"); see DATA_LICENCES.md.
# Pinned by digest: the postgis/postgis:17-3.5 image index as of 2026-08-31 (PostgreSQL 17,
# PostGIS 3.5, linux/amd64). To update: look up the tag's current digest, replace it here, then
# make up, make load, make test.
FROM postgis/postgis:17-3.5@sha256:01a6a70e41e6c4467c8f55f6063555ed72db2d6662cd0d571040d42eadaeb6f6

# PROJ in this image reads grids from /usr/share/proj (network access is off).
# --checksum pins the exact file; --chmod because remote ADD files are 0600 (postgres must read it).
ADD --chmod=644 \
    --checksum=sha256:5d6ed64d2119952c4c559fa1fccbc594b6520fc3ec3ef2fc10be13202c4384fa \
    https://cdn.proj.org/uk_os_OSTN15_NTv2_OSGBtoETRS.tif /usr/share/proj/uk_os_OSTN15_NTv2_OSGBtoETRS.tif
