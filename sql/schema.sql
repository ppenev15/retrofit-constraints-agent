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
CREATE VIEW src.home AS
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
ORDER BY e.uprn, e.registration_date DESC;

-- Which homes each NHLE entry covers, and how we know (filled by scripts/load.py).
--   point_in_polygon : UPRN within 1 m of a mapped NHLE polygon (> 10 m2; most NHLE polygons are ~3 m2 markers)
--   address_range    : NHLE entry name gives house numbers on the home's street (e.g. '96-101, WALTON STREET')
--                      and the home is within 80 m of the NHLE point
CREATE TABLE src.listed_home_match (
  uprn       bigint NOT NULL,
  list_entry bigint NOT NULL REFERENCES src.listed_building,
  method     text   NOT NULL,
  detail     text,                -- shown to the LLM: never contains the matched house number
  house_no   text,                -- local audit only (make listed-report)
  PRIMARY KEY (uprn, list_entry)
);
