# Data sources, licences and attribution

Study area: Jericho and Osney Town, Oxford (EPSG:27700 bbox 449800,205600 – 451100,207400).
All data retrieved 2026-12-01. Raw downloads and extracts live in `data/`, which is gitignored; this
repository contains code, the eval questions (UPRNs plus open-data record ids) and street-level EPC
aggregates only.

"Verified" below means the licence text was read from the publisher's own page, file or service
metadata during this build. "Not verified" means the publisher page could not be read by automated
fetch. Confirm those by hand before publishing.

| Source | Used for | Licence | Status |
|---|---|---|---|
| OS Open Map Local (Building, Road), tile SP | building footprints (roof-share estimate) | OGL v3.0 (OS OpenData) | Verified (licence.txt in download) |
| OS Open UPRN (Oct 2026 release) | home locations | OGL v3.0 (OS OpenData) | Verified (licence.txt in download) |
| planning.data.gov.uk `conservation-area` | conservation area status | OGL v3.0 | Verified (dataset page) |
| planning.data.gov.uk `article-4-direction-area` + `permitted-development-right` | Article 4 areas and rights removed | OGL v3.0 | Verified (dataset page) |
| planning.data.gov.uk `listed-building-outline` (Oxford City Council outlines with UPRNs; only entity, NHLE entry, UPRN and outline are loaded) | listed building matcher (outline UPRN) | OGL v3.0, Crown copyright attribution | Verified (dataset API: `licence: ogl3`, `attribution: crown-copyright`, 2026-12-05) |
| Historic England NHLE (listed building points/polygons, ArcGIS service) | listed building status | OGL (service metadata) | Verified (service copyrightText); terms page returned HTTP 403 |
| Environment Agency Flood Map for Planning, wider extract (study bbox + 2.5 km, `flood_zone_wide`) | web map display only (the tools do not read it) | as the row below | as the row below |
| Environment Agency Flood Map for Planning (Rivers and Sea), Flood Zones 2 and 3 | flood zone | Free reuse per WFS access constraints; dataset licence page not readable | **Not verified** (expected OGL v3.0) |
| PVGIS v5.3 PVcalc (EU JRC), called at runtime | PV yield estimates | Commission reuse policy | **Not verified** |
| OpenStreetMap raster tiles (web map basemap, loaded by the browser) | basemap | ODbL; tile usage policy applies | Not verified in this build |
| OS Maps API ZXY, Light_3857 (default) and Road_3857 (web map, needs OS_API_KEY; OS Data Hub OpenData plan) | basemap | OS OpenData, zooms 7–16 only (premium 17–20 never requested) | Zoom split verified (OS docs, see below). Plan, caching and proxy terms **not verified** (OS Data Hub pages did not render for automated fetch) |
| PROJ grid `uk_os_OSTN15_NTv2_OSGBtoETRS.tif` (PROJ-data `uk_os`, converted from OS OSTN15 NTv2), built into the `retrofit-db` image | EPSG:27700 → 4326 for the web map (OSTN15) | BSD-2-Clause | Verified (PROJ-data `uk_os/uk_os_README.txt` and the file's TIFF copyright tag) |
| MHCLG EPC register API (domestic) | home energy facts | OGL v3.0 **except address fields** | Verified (licensing-restrictions page) |

## Attribution statements

**Ordnance Survey** (from `licence.txt` in both OS downloads):
> Contains Ordnance Survey data © Crown copyright and database right 2026.
> Your use of OS OpenData is subject to the terms at http://os.uk/opendata/licence.

**planning.data.gov.uk** (conservation areas; attribution shown on
https://www.planning.data.gov.uk/dataset/conservation-area):
> © Historic England 2026. Contains Ordnance Survey data © Crown copyright and database right 2026.
> The Historic England GIS Data contained in this material was obtained on 2026-12-01. The most publicly
> available up to date Historic England GIS Data can be obtained from HistoricEngland.org.uk.

Article 4 direction areas (https://www.planning.data.gov.uk/dataset/article-4-direction-area):
> © Crown copyright and database right 2026. Licensed under the Open Government Licence v3.0.

Underlying designations: Oxford City Council (organisation-entity 251).

**Historic England NHLE** (ArcGIS service `National_Heritage_List_for_England_NHLE_v02_VIEW`, copyrightText):
> © Crown Copyright 2026. Contains Ordnance Survey data © Crown copyright and database right 2026. Released under OGL.

The planning.data Historic England attribution above also applies.

**Environment Agency**:
> © Environment Agency copyright and/or database right 2026. Contains Ordnance Survey data © Crown copyright and database right 2026.

This is the standard EA wording, but it was *not verified* from the dataset page
(https://environment.data.gov.uk/dataset/04532375-a198-476e-985e-0579a0a11b47 did not render for automated
fetch). The WFS GetCapabilities AccessConstraints says: "These datasets have been made freely available by
Defra and its agencies for your use."

**OSTN15 grid** (https://cdn.proj.org/uk_os_OSTN15_NTv2_OSGBtoETRS.tif, sha256
`5d6ed64d2119952c4c559fa1fccbc594b6520fc3ec3ef2fc10be13202c4384fa`, fetched 2026-12-03 by
`docker/db/Dockerfile`; a local copy for tests via `make proj-grid` sits in gitignored `data/proj/`). The file's
TIFF copyright tag says:
> Derived from work by Ordnance Survey. The 2-Clause BSD License https://opensource.org/licenses/bsd-license.php

PROJ-data's `uk_os/uk_os_README.txt` lists the same licence for "United Kingdom: OSGB36 -> ETRS89"
(source: Ordnance Survey, "GeoTIFF converted from NTv2"). The grid is not committed here. BSD-2-Clause
requires keeping the notice if the image or the file is redistributed.

**OS Maps API basemap** (read 2026-12-03):
- Zoom limit: https://docs.os.uk/os-apis/accessing-os-apis/os-maps-api/layers-and-styles. For EPSG:3857
  (Road, Outdoor, Light) zooms 7–16 are "Open data" (Open Zoomstack) and 17–20 are "Premium data" (OS
  MasterMap Topography). "Open layers are available to all users of the API regardless of which Data
  Hub plan is used, at no cost." There is no Leisure style in 3857.
- What the map does: the browser source has `maxzoom` 16, so MapLibre enlarges the zoom-16 tiles closer
  in. The proxy refuses any zoom outside 7–16 without calling OS, so no premium tile is ever requested.
- Key handling: https://docs.os.uk/os-apis/core-concepts/authentication says "Public interactive web
  map | Use a backend proxy service. Do not embed OS credentials in client-side JavaScript." It also
  documents a `key` HTTP header, which the proxy uses so the key never appears in a URL. The proxy
  serves only the two fixed styles at 7–16 on 127.0.0.1, so it is not an open proxy.
- Rate limit: https://docs.os.uk/os-apis/core-concepts/rate-limiting-policy gives 600 transactions per
  minute for live-mode projects and 50 for development mode. OS answers 429 above the limit, and the
  proxy passes the 429 on.
- Attribution: the copyright statement from OS's branding repo
  (https://github.com/OrdnanceSurvey/os-api-branding, `os-api-branding.js`) is shown in the map's
  attribution with the current year:
  > Contains OS data © Crown copyright and database rights YYYY

- Branding (source: https://docs.os.uk/os-apis/core-concepts/os-api-branding, read 2026-12-03). The page
  says: "Our logo should be positioned in the embedded map window", "Our copyright statement, terms
  and conditions and error reporting link should be positioned within the embedded map", "The logo
  should remain the same size at all times", and "Our full colour logo is the preferred application
  option on a digital map". The map shows:
  - the full-colour logo, `img/os-logo-maps.svg` from https://github.com/OrdnanceSurvey/os-api-branding
    (repository licence: OGL v3.0, per its README), vendored as `web/static/os/os-logo-maps.svg`. It is
    90×24 px, fixed size, bottom-left inside the map with an 8 px clear zone, and shown while an OS
    basemap is on. Checked inert: only `svg`/`g`/`path` elements, no script, no links;
  - the statement, followed by "OS terms" and "Report an error" links, in the in-map attribution.
- **Link targets** (confirmed by the owner 2026-12-03): OS's branding page and repo name the two links
  but give no URLs; the example images show only the logo and statement. The map uses OS's own pages:
  - *OS terms* → https://osdatahub.os.uk/support/legal/api-terms ("OS API Service Terms", linked from
    https://docs.os.uk/os-apis/core-concepts/authentication);
  - *Report an error* → https://www.ordnancesurvey.co.uk/contact-us (the support contact linked from
    the branding page).

  Both are set in `web/app.py` (`OS_TERMS_URL`, `OS_ERROR_URL`).
- **Not verified**: the OS Data Hub plans page and the OS API Service Terms
  (https://osdatahub.os.uk/support/legal/api-terms) did not render for automated fetch. Check how the
  OpenData plan handles premium requests and any caching terms by hand. Tiles are only cached by the
  browser (`Cache-Control: private, max-age=86400`); the server keeps no tile store.

**PVGIS**: results are cited per request (`PVGIS:<hash>` holds the full request URL). Reuse and citation
terms were *not verified* (the JRC pages did not render for automated fetch). Check
https://joint-research-centre.ec.europa.eu/photovoltaic-geographical-information-system-pvgis_en.

## EPC data: reuse terms found

Source: https://get-energy-performance-data.communities.gov.uk/guidance/licensing-restrictions and
`/guidance/data-protection-requirements` (read 2026-12-01).

- "All data fields other than the address and postcode data (address, address 1, address 2, address 3,
  postcode) available via this website are licensed under the Open Government Licence v3.0, which includes
  Ordnance Survey UPRNs."
- Address data: "MHCLG has published the address data with the consent of Ordnance Survey and Royal Mail
  Group Limited; Ordnance Survey and Royal Mail Group Limited reserve all their respective copyright,
  database rights, trademarks and other intellectual property rights." Use is limited to listed
  energy-performance purposes. Other uses need a licence from OS/Royal Mail, and the full copyright notice
  must accompany any address data that is shared.
- Data protection: "Please note that this data contains personal data." Address-level EPC data is personal
  data under UK GDPR.

How this repo complies:
- EPC certificates, search results and addresses stay in `data/epc/` and the local PostGIS only, and are
  never committed.
- The committed EPC-derived output is `reports/epc_aggregates.csv`: street-level counts, with cells under 5
  suppressed and no addresses, UPRNs or certificate numbers.
- Eval questions refer to homes by UPRN (OGL). Addresses are filled in at run time from the local DB.
  Per-home suitability expectations, which are derived from EPC rows, are kept in `data/eval/`.
- Agent answers that contain addresses are written only to `data/eval/` and the terminal.
