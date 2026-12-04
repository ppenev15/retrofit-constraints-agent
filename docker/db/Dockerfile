# syntax=docker/dockerfile:1.7
# PostGIS for this project, plus the OSTN15 grid so EPSG:27700 -> EPSG:4326 uses OSTN15
# (about 0.1 m) instead of the EPSG:1314 Helmert fallback (about 2 m).
# Grid: PROJ-data uk_os, converted from Ordnance Survey's OSTN15_NTv2_OSGBtoETRS.gsb.
# Licence: BSD-2-Clause ("Derived from work by Ordnance Survey"); see DATA_LICENCES.md.
# Pinned by digest (the 16-3.4 tag has not changed since 2024-10-14: PostgreSQL 16.4, PostGIS 3.4,
# linux/amd64). A newer PostgreSQL 16.x means moving to postgis/postgis:16-3.5 (PostGIS 3.5): re-run
# make test after that change.
FROM postgis/postgis:16-3.4@sha256:44126d872ac91993766c341e369c539e8196614321765d36a6f1bab0419a5fa5

# PROJ 7.2.1 in this image reads grids from /usr/share/proj (network access is off).
# --checksum pins the exact file; --chmod because remote ADD files are 0600 (postgres must read it).
ADD --chmod=644 \
    --checksum=sha256:5d6ed64d2119952c4c559fa1fccbc594b6520fc3ec3ef2fc10be13202c4384fa \
    https://cdn.proj.org/uk_os_OSTN15_NTv2_OSGBtoETRS.tif /usr/share/proj/uk_os_OSTN15_NTv2_OSGBtoETRS.tif
