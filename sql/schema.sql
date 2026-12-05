-- All geometries stored in EPSG:27700 (British National Grid).
CREATE EXTENSION IF NOT EXISTS postgis;

DROP SCHEMA IF EXISTS src CASCADE;
CREATE SCHEMA src;

-- Provenance for every loaded dataset (cited by negative "checked, none found" results).
CREATE TABLE src.dataset (
  dataset      text PRIMARY KEY,      -- e.g. 'conservation-area'
  publisher    text NOT NULL,
  source_url   text NOT NULL,
  retrieved    date NOT NULL,
  licence      text NOT NULL,
  n_features   int  NOT NULL
);

CREATE TABLE src.os_uprn (
  uprn bigint PRIMARY KEY,
  geom geometry(Point, 27700) NOT NULL
);

CREATE TABLE src.os_building (
  id       text PRIMARY KEY,           -- OS Open Map Local feature ID (GUID)
  featcode int,
  geom     geometry(MultiPolygon, 27700) NOT NULL
);

CREATE TABLE src.os_road (
  id        text PRIMARY KEY,
  name      text,
  classification text,
  geom      geometry(MultiLineString, 27700) NOT NULL
);

CREATE TABLE src.conservation_area (
  entity           bigint PRIMARY KEY, -- planning.data.gov.uk entity number
  reference        text,               -- LPA reference
  name             text NOT NULL,
  designation_date date,
  document_url     text,
  organisation     text,
  geom             geometry(MultiPolygon, 27700) NOT NULL
);

CREATE TABLE src.article4_area (
  entity       bigint PRIMARY KEY,
  reference    text,
  name         text NOT NULL,
  start_date   date,
  notes        text,
  pd_rights    text[] NOT NULL DEFAULT '{}',  -- permitted-development-right codes removed
  geom         geometry(MultiPolygon, 27700) NOT NULL
);

CREATE TABLE src.pd_right (
  reference text PRIMARY KEY,  -- e.g. '14A'
  entity    bigint,
  name      text NOT NULL
);

CREATE TABLE src.listed_building (
  list_entry  bigint PRIMARY KEY,   -- NHLE list entry number
  name        text NOT NULL,
  grade       text NOT NULL,
  list_date   date,
  hyperlink   text,
  geom_point  geometry(Point, 27700),
  geom        geometry(MultiPolygon, 27700)
);

CREATE TABLE src.flood_zone (
  id           text PRIMARY KEY,    -- EA feature id
  flood_zone   text NOT NULL,       -- FZ2 / FZ3
  flood_source text,
  origin       text,
  geom         geometry(MultiPolygon, 27700) NOT NULL
);

-- EPC: local only. Never exported row-level; see scripts/epc_aggregates.py.
CREATE TABLE src.epc_certificate (
  certificate_number text PRIMARY KEY,
  uprn               bigint NOT NULL,
  address            text NOT NULL,
  street             text NOT NULL,
  postcode           text,
  registration_date  date,
  schema_type        text,
  band               text,
  rating             int,
  dwelling_type      text,
  floor_area_m2      numeric,
  age_band           text,
  walls              text,
  roof               text,
  floor              text,
  main_heating       text,
  hot_water          text,
  windows            text,
  mains_gas          text,
  raw                jsonb NOT NULL
);
CREATE INDEX ON src.epc_certificate (uprn);

CREATE INDEX ON src.os_uprn USING gist (geom);
CREATE INDEX ON src.os_building USING gist (geom);
CREATE INDEX ON src.os_road USING gist (geom);
CREATE INDEX ON src.conservation_area USING gist (geom);
CREATE INDEX ON src.article4_area USING gist (geom);
CREATE INDEX ON src.listed_building USING gist (geom);
CREATE INDEX ON src.listed_building USING gist (geom_point);
CREATE INDEX ON src.flood_zone USING gist (geom);

-- A "home" = a UPRN in the study area with an EPC on a study street.
-- Materialised (the panel reads it about 10 times per home): scripts/load.py runs
-- REFRESH MATERIALIZED VIEW src.home after loading EPCs. Building counts are precomputed here.
CREATE MATERIALIZED VIEW src.home AS
WITH latest AS (
  SELECT DISTINCT ON (e.uprn)
    e.uprn, e.address, e.street, e.postcode, e.certificate_number,
    u.geom,
    b.id AS building_id,
    b.geom AS building_geom
  FROM src.epc_certificate e
  JOIN src.os_uprn u ON u.uprn = e.uprn
  LEFT JOIN LATERAL (
    SELECT id, geom FROM src.os_building b
    WHERE ST_DWithin(b.geom, u.geom, 3)
    ORDER BY ST_Distance(b.geom, u.geom) LIMIT 1
  ) b ON true
  ORDER BY e.uprn, e.registration_date DESC
)
SELECT l.*,
  ST_Area(l.building_geom) AS building_area_m2,
  CASE WHEN l.building_id IS NULL THEN 0
       ELSE count(*) OVER (PARTITION BY l.building_id) END AS homes_in_building,
  (SELECT count(*) FROM src.os_uprn u2 WHERE ST_Intersects(u2.geom, l.building_geom)) AS uprns_in_building
FROM latest l
WITH NO DATA;
CREATE UNIQUE INDEX ON src.home (uprn);
CREATE INDEX ON src.home (building_id);
CREATE INDEX ON src.home (certificate_number);
CREATE INDEX ON src.home USING gist (geom);

-- Display only (web map). Refreshed by scripts/load.py after src.home.
-- Study area: one outline per neighbourhood, the convex hull of its homes' footprints plus 20 m.
CREATE MATERIALIZED VIEW src.study_area AS
SELECT area, name, ST_Multi(ST_Buffer(ST_ConvexHull(ST_Collect(coalesce(building_geom, geom))), 20))
         ::geometry(MultiPolygon, 27700) AS geom
FROM (SELECT h.*,
             CASE WHEN street IN ('EAST STREET', 'BRIDGE STREET') THEN 'osney' ELSE 'jericho' END AS area,
             CASE WHEN street IN ('EAST STREET', 'BRIDGE STREET')
                  THEN 'Osney Town: East Street, Bridge Street'
                  ELSE 'Jericho: Walton, Cardigan, Canal and Great Clarendon Streets' END AS name
      FROM src.home h) h
GROUP BY area, name
WITH NO DATA;

-- EA flood zones for the web map only (study bbox + 2.5 km, scripts/fetch_flood_display.py).
-- The tools never read this table.
CREATE TABLE src.flood_zone_wide (LIKE src.flood_zone INCLUDING ALL);

-- Flood zone extents used by the tools' near-boundary rule: the EA records dissolved per zone (EA
-- serves them as tiles, so a record edge can be an internal tile seam; the dissolved edge is the real
-- zone edge). 'FZ2' = the Zone 2 extent, which includes Zone 3; 'FZ3' = the Zone 3 extent.
CREATE MATERIALIZED VIEW src.flood_extent AS
SELECT z.zone, array_agg(f.id ORDER BY f.id) AS records,
       ST_Multi(ST_UnaryUnion(ST_Collect(ST_MakeValid(f.geom)), 0.01))::geometry(MultiPolygon, 27700) AS geom
FROM src.flood_zone f,
     LATERAL (SELECT 'FZ2' AS zone UNION ALL SELECT 'FZ3' WHERE f.flood_zone = 'FZ3') z
GROUP BY z.zone
WITH NO DATA;

-- Flood zones for the map: the wide extract dissolved per zone (no seams) and clipped to the study bbox
-- + 2 km, which is also the map's pan limit (maxBounds), so no cut edge can be on screen. Inside the box
-- every edge is the data's own. Parts under 5 m2 are union artefacts. `records` lists the src.flood_zone
-- records (the ones the tools cite) inside each shape. Box: config.FLOOD_DISPLAY_CLIP_M.
CREATE MATERIALIZED VIEW src.flood_zone_display AS
WITH box AS (SELECT ST_MakeEnvelope(449800 - 2000, 205600 - 2000, 451100 + 2000, 207400 + 2000, 27700) AS g),
src_rows AS (SELECT * FROM src.flood_zone_wide UNION SELECT * FROM src.flood_zone),
zones AS (
  SELECT z.zone, f.geom
  FROM src_rows f, LATERAL (SELECT 'FZ2' AS zone UNION ALL SELECT 'FZ3' WHERE f.flood_zone = 'FZ3') z
),
merged AS (
  SELECT zone, ST_Intersection(ST_UnaryUnion(ST_Collect(ST_MakeValid(geom)), 0.01), (SELECT g FROM box)) AS g
  FROM zones GROUP BY zone
)
SELECT m.zone,
       (SELECT array_agg(f.id ORDER BY f.id) FROM src.flood_zone f
        WHERE (m.zone = 'FZ2' OR f.flood_zone = 'FZ3')) AS records,
       ST_Multi(ST_Collect(d.geom) FILTER (WHERE ST_Area(d.geom) >= 5))::geometry(MultiPolygon, 27700) AS geom
FROM merged m, LATERAL ST_Dump(m.g) d
GROUP BY m.zone
WITH NO DATA;

-- Display transform EPSG:27700 -> EPSG:4326 with OSTN15 (the grid ships in docker/db/Dockerfile).
-- An explicit pipeline, so a missing grid is an error, never a silent fall-back to the
-- EPSG:1314 Helmert (about 2 m). ETRS89 is taken as WGS 84 (EPSG:1149 null transformation),
-- as PROJ itself does for "OSGB36 to WGS 84 (9)".
CREATE FUNCTION src.to_wgs84(g geometry) RETURNS geometry
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
  SELECT ST_TransformPipeline(g,
    '+proj=pipeline +step +inv +proj=tmerc +lat_0=49 +lon_0=-2 +k=0.9996012717 +x_0=400000 '
    '+y_0=-100000 +ellps=airy +step +proj=hgridshift +grids=uk_os_OSTN15_NTv2_OSGBtoETRS.tif '
    '+step +proj=unitconvert +xy_in=rad +xy_out=deg', 4326)
$$;

-- Oxford City Council listed-building outlines (planning.data.gov.uk listed-building-outline, OGL v3):
-- one building outline per row, with the NHLE entry it belongs to and the UPRN the council gives it.
-- Names/descriptions (addresses) are not stored.
CREATE TABLE src.listed_building_outline (
  entity      bigint PRIMARY KEY,   -- planning.data.gov.uk entity
  list_entry  bigint NOT NULL,      -- NHLE list entry (may be outside src.listed_building)
  uprn        bigint,
  geom        geometry(MultiPolygon, 27700)
);
CREATE INDEX ON src.listed_building_outline (uprn);

-- Which homes each NHLE entry covers, and how we know (filled by scripts/load.py, in this order;
-- a home already matched to an entry keeps its first method).
--   point_in_polygon : UPRN within 1 m of a mapped NHLE polygon (> 10 m2; most NHLE polygons are ~3 m2 markers)
--   address_range    : NHLE entry name gives house numbers on the home's street (e.g. '96-101, WALTON STREET')
--                      and the home is within 80 m of the NHLE point
--   outline_uprn     : the home's UPRN is the UPRN of an Oxford City Council listed-building outline
CREATE TABLE src.listed_home_match (
  uprn       bigint NOT NULL,
  list_entry bigint NOT NULL REFERENCES src.listed_building,
  method     text   NOT NULL,
  detail     text,                -- shown to the LLM: never contains the matched house number
  house_no   text,                -- local audit only (make listed-report)
  PRIMARY KEY (uprn, list_entry)
);
