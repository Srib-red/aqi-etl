-- queries.sql : business queries for the India air quality ETL project
-- Tables: dim_city, air_quality_hourly, weather_hourly, aqi_categories
-- Run: psql -h localhost -U etl_user -d air_quality_etl -f queries.sql
-- Note: us_aqi is 24h-smoothed, so hourly questions (hour of day, wind) use pm2_5.
--
-- Business questions: WHICH cities are worst (Q1-Q2), WHEN does pollution peak (Q3-Q4),
-- WHICH weather makes it worse (Q5-Q6).


-- Q1. Which cities have the most days of unhealthy air (daily average AQI >= 151)?
-- Why:  decides where to put health-system capacity first.
-- Uses: CTE, LEFT JOIN, RANK()
WITH daily AS (
    SELECT city_id, ts::date AS day, AVG(us_aqi) AS avg_aqi
    FROM air_quality_hourly
    GROUP BY city_id, ts::date
),
bad_days AS (
    SELECT city_id, COUNT(*) AS unhealthy_days
    FROM daily
    WHERE avg_aqi >= 151
    GROUP BY city_id
)
SELECT c.city,
       COALESCE(b.unhealthy_days, 0) AS unhealthy_days,
       RANK() OVER (ORDER BY COALESCE(b.unhealthy_days, 0) DESC) AS risk_rank
FROM dim_city c
LEFT JOIN bad_days b USING (city_id)
ORDER BY risk_rank, c.city;


-- Q2. What share of days does each city spend in each AQI category, and what advice applies?
-- Why:  turns the numbers into the advisory text a health department would issue.
-- Uses: CTE, range JOIN to aqi_categories, SUM() OVER for percentages
WITH daily AS (
    SELECT city_id, ts::date AS day, ROUND(AVG(us_aqi))::int AS avg_aqi
    FROM air_quality_hourly
    GROUP BY city_id, ts::date
),
labelled AS (
    SELECT d.city_id, k.category, k.min_aqi, k.health_advice, COUNT(*) AS days
    FROM daily d
    JOIN aqi_categories k ON d.avg_aqi BETWEEN k.min_aqi AND k.max_aqi
    GROUP BY d.city_id, k.category, k.min_aqi, k.health_advice
)
SELECT c.city, l.category, l.days,
       ROUND(100.0 * l.days / SUM(l.days) OVER (PARTITION BY l.city_id), 1) AS pct_of_days,
       l.health_advice
FROM labelled l
JOIN dim_city c USING (city_id)
ORDER BY c.city, l.min_aqi;


-- Q3. At what hour of the day is each city's air worst, and at what hour is it best?
-- Why:  worst hour = when to issue warnings; best hour = safest window for outdoor activity.
-- Uses: CTE, ROW_NUMBER() x2 (DESC / ASC), conditional aggregation
WITH hourly AS (
    SELECT city_id, EXTRACT(HOUR FROM ts)::int AS hr, AVG(pm2_5) AS avg_pm25
    FROM air_quality_hourly
    GROUP BY city_id, EXTRACT(HOUR FROM ts)
),
ranked AS (
    SELECT city_id, hr, avg_pm25,
           ROW_NUMBER() OVER (PARTITION BY city_id ORDER BY avg_pm25 DESC) AS rn_worst,
           ROW_NUMBER() OVER (PARTITION BY city_id ORDER BY avg_pm25 ASC)  AS rn_best
    FROM hourly
)
SELECT c.city,
       MAX(CASE WHEN rn_worst = 1 THEN hr END) AS worst_hour,
       ROUND(MAX(CASE WHEN rn_worst = 1 THEN avg_pm25 END)::numeric, 1) AS pm25_worst,
       MAX(CASE WHEN rn_best = 1 THEN hr END)  AS best_hour,
       ROUND(MAX(CASE WHEN rn_best = 1 THEN avg_pm25 END)::numeric, 1)  AS pm25_best
FROM ranked r
JOIN dim_city c USING (city_id)
WHERE rn_worst = 1 OR rn_best = 1
GROUP BY c.city
ORDER BY pm25_worst DESC;


-- Q4. How does PM2.5 trend over the weeks (7-day moving average) for Delhi, Kanpur and Chennai?
-- Why:  separates the underlying seasonal trend (e.g. the November surge) from daily noise.
-- Uses: CTE, window frame (ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)
WITH daily AS (
    SELECT city_id, ts::date AS day, AVG(pm2_5) AS avg_pm25
    FROM air_quality_hourly
    GROUP BY city_id, ts::date
),
smoothed AS (
    SELECT city_id, day, avg_pm25,
           AVG(avg_pm25) OVER w AS avg_7d,
           COUNT(*)      OVER w AS n
    FROM daily
    WINDOW w AS (PARTITION BY city_id ORDER BY day ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)
)
SELECT c.city, s.day,
       ROUND(s.avg_pm25::numeric, 1) AS daily_pm25,
       ROUND(s.avg_7d::numeric, 1)   AS pm25_7day_avg
FROM smoothed s
JOIN dim_city c USING (city_id)
WHERE c.city IN ('Delhi', 'Kanpur', 'Chennai') AND s.n = 7
ORDER BY c.city, s.day;


-- Q5. Does low wind make the air worse? (PM2.5 relative to each city's own average; 1.0 = normal)
-- Why:  shows whether calm-wind forecasts should trigger an advisory.
-- Uses: JOIN air + weather on (city_id, ts), CTE baseline, GROUP BY, HAVING
WITH city_base AS (
    SELECT city_id, AVG(pm2_5) AS city_avg
    FROM air_quality_hourly
    GROUP BY city_id
)
SELECT w.wind_bucket,
       COUNT(*) AS hours,
       ROUND(AVG(a.pm2_5)::numeric, 1) AS avg_pm25,
       ROUND(AVG(a.pm2_5 / b.city_avg)::numeric, 2) AS relative_pm25_index
FROM air_quality_hourly a
JOIN weather_hourly w ON a.city_id = w.city_id AND a.ts = w.ts
JOIN city_base b ON b.city_id = a.city_id
GROUP BY w.wind_bucket
HAVING COUNT(*) >= 100
ORDER BY MIN(w.wind_speed);


-- Q6. Is PM2.5 lower on rainy days than on dry days (rainy = daily rain >= 2 mm)?
-- Why:  shows how much rain cleans the air, so rain forecasts can ease advisories.
-- Uses: CTE, JOIN air + weather, CASE, GROUP BY, HAVING
WITH daily AS (
    SELECT a.city_id, a.ts::date AS day,
           AVG(a.pm2_5) AS avg_pm25,
           SUM(w.precipitation) AS rain_mm
    FROM air_quality_hourly a
    JOIN weather_hourly w ON a.city_id = w.city_id AND a.ts = w.ts
    GROUP BY a.city_id, a.ts::date
)
SELECT c.city,
       ROUND(AVG(CASE WHEN d.rain_mm >= 2 THEN d.avg_pm25 END)::numeric, 1) AS pm25_rainy_days,
       ROUND(AVG(CASE WHEN d.rain_mm <  2 THEN d.avg_pm25 END)::numeric, 1) AS pm25_dry_days,
       ROUND((100 * (1 - AVG(CASE WHEN d.rain_mm >= 2 THEN d.avg_pm25 END)
                       / NULLIF(AVG(CASE WHEN d.rain_mm < 2 THEN d.avg_pm25 END), 0)))::numeric, 1)
           AS pct_reduction_with_rain
FROM daily d
JOIN dim_city c USING (city_id)
GROUP BY c.city
HAVING COUNT(*) FILTER (WHERE d.rain_mm >= 2) > 0
ORDER BY pct_reduction_with_rain DESC;
