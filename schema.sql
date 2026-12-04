-- schema.sql : tables for the air quality ETL project (PostgreSQL)
-- Re-runnable: drops and recreates everything. load.py runs this file first.
-- Timestamps are TIMESTAMP WITHOUT TIME ZONE holding Asia/Kolkata (IST) local time,
-- because the APIs were called with timezone=Asia/Kolkata.
-- Units are the API defaults: pollutants in ug/m3, us_aqi on the US AQI scale,
-- temperature in degrees C, humidity in percent, wind in km/h, precipitation in mm per hour.

DROP TABLE IF EXISTS weather_hourly;
DROP TABLE IF EXISTS air_quality_hourly;
DROP TABLE IF EXISTS aqi_categories;
DROP TABLE IF EXISTS dim_city;

CREATE TABLE dim_city (
    city_id    SMALLINT      PRIMARY KEY,
    city       VARCHAR(50)   NOT NULL UNIQUE,
    state      VARCHAR(50)   NOT NULL,
    latitude   NUMERIC(8,4)  NOT NULL CHECK (latitude  BETWEEN -90  AND 90),
    longitude  NUMERIC(8,4)  NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    region     VARCHAR(20)   NOT NULL
);

CREATE TABLE aqi_categories (
    category       VARCHAR(40)  PRIMARY KEY,
    min_aqi        SMALLINT     NOT NULL,
    max_aqi        SMALLINT     NOT NULL,
    health_advice  TEXT         NOT NULL,
    CHECK (min_aqi <= max_aqi)
);

CREATE TABLE air_quality_hourly (
    city_id       SMALLINT     NOT NULL REFERENCES dim_city (city_id),
    ts            TIMESTAMP    NOT NULL,
    pm2_5         NUMERIC(9,2) CHECK (pm2_5  BETWEEN 0 AND 1000),
    pm10          NUMERIC(9,2) CHECK (pm10   BETWEEN 0 AND 2000),
    no2           NUMERIC(9,2) CHECK (no2    BETWEEN 0 AND 1000),
    o3            NUMERIC(9,2) CHECK (o3     BETWEEN 0 AND 1000),
    so2           NUMERIC(9,2) CHECK (so2    BETWEEN 0 AND 2000),
    co            NUMERIC(9,2) CHECK (co     BETWEEN 0 AND 50000),
    us_aqi        SMALLINT     CHECK (us_aqi BETWEEN 0 AND 500),
    aqi_category  VARCHAR(40)  REFERENCES aqi_categories (category),
    PRIMARY KEY (city_id, ts)
);

CREATE TABLE weather_hourly (
    city_id        SMALLINT     NOT NULL REFERENCES dim_city (city_id),
    ts             TIMESTAMP    NOT NULL,
    temp_c         NUMERIC(5,2) CHECK (temp_c        BETWEEN -10 AND 55),
    humidity       NUMERIC(5,1) CHECK (humidity      BETWEEN 0 AND 100),
    wind_speed     NUMERIC(6,2) CHECK (wind_speed    BETWEEN 0 AND 200),
    wind_bucket    VARCHAR(10)  CHECK (wind_bucket IN ('Calm', 'Light', 'Moderate', 'Strong')),
    precipitation  NUMERIC(6,2) CHECK (precipitation BETWEEN 0 AND 200),
    PRIMARY KEY (city_id, ts)
);

-- The primary keys already index (city_id, ts). These help queries that group by time only.
CREATE INDEX idx_air_quality_ts ON air_quality_hourly (ts);
CREATE INDEX idx_weather_ts     ON weather_hourly (ts);
