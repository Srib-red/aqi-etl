# India Air Quality ETL: where, when and why air is worst

## 1. Business problem

A public health department in India needs to know:
1. **Which cities** have the most hazardous air?
2. **When** does pollution peak (hour of day, time of year)?
3. **Which weather conditions** make it worse?

The answers let the department **time health advisories** (e.g. evening warnings, a November alert) and **target interventions** at the cities that need standing action rather than occasional alerts.

## 2. Why this data helps

Ground sensors cover few Indian cities consistently. Open-Meteo gives hourly, gap-free, comparable data for any coordinates, so 15 cities can be compared on one scale. Hourly air quality joined to hourly weather lets us answer all three questions from one database.

| Source | Endpoint | Variables |
|---|---|---|
| Open-Meteo Air Quality API | `air-quality-api.open-meteo.com/v1/air-quality` | pm2_5, pm10, nitrogen_dioxide, ozone, sulphur_dioxide, carbon_monoxide, us_aqi |
| Open-Meteo Historical Weather API | `archive-api.open-meteo.com/v1/archive` | temperature_2m, relative_humidity_2m, wind_speed_10m, precipitation |

- **Cities (15):** Delhi, Mumbai, Kolkata, Chennai, Bengaluru, Hyderabad, Pune, Ahmedabad, Lucknow, Patna, Jaipur, Kanpur, Chandigarh, Guwahati, Bhopal.
- **Window:** 2026-08-28 to 2026-11-26 (identical for both APIs; it ends on Nov 26 to avoid the ~5-day lag in historical weather). This covers the late monsoon, the post-monsoon season and Diwali.
- **Timezone:** `Asia/Kolkata` (IST) for every request.
- **Units (API defaults, confirmed from responses):** pollutants µg/m³, US AQI, °C, % humidity, wind km/h, precipitation mm.

**Attribution:** Weather and air quality data by [Open-Meteo.com](https://open-meteo.com) (CC BY 4.0). Air quality is based on Copernicus Atmosphere Monitoring Service (CAMS) data; historical weather is based on ERA5-type reanalysis from Copernicus.

## 3. Pipeline

```
extract.py ──> data/raw/*.json ──> transform.py ──> data/clean/*.csv ──> load.py ──> PostgreSQL ──> queries.sql
                 (untouched)      (check, validate,    + outputs/figures            (idempotent)
                                   standardize, plot)    + validation_report.json
```

| File | Role |
|---|---|
| `config.py` | Cities, date window, variables, paths, DB URL |
| `extract.py` | One call per city per API; retries; skips existing files (`--force` re-fetches); writes `_manifest.json` |
| `transform.py` | Data checks, standardization, validation, 7 figures |
| `schema.sql` / `load.py` | Tables with PK/FK/CHECK constraints; drop-and-recreate load in one transaction, then row-count checks |
| `queries.sql` | 6 business queries |

### Run it

```powershell
python -m venv .venv ; .venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env          # then set DATABASE_URL
python extract.py               # demo: reads saved files, no live API calls
python transform.py
python load.py
psql -h localhost -U etl_user -d air_quality_etl -f queries.sql -o outputs/query_results.txt
```

## 4. Extract

30 raw JSON files (15 cities × 2 APIs), 2,184 hourly rows each (91 days × 24). Responses are validated before saving (all variables present, equal lengths, expected row count, UTC offset +05:30). The manifest records exact request parameters and fetch time.

## 5. Transform

- **Standardize:** API names to schema names (`nitrogen_dioxide` → `no2`, etc.); `city_id` surrogate key; `wind_bucket` (Calm <5, Light 5–15, Moderate 15–25, Strong ≥25 km/h); `aqi_category` from the US AQI scale.
- **Check:** the script confirms the data is complete and plausible, and stops with a clear message if not. Result: 0 nulls, 0 duplicate city/hour rows, exactly 2,184 hours for every city and no values outside plausible ranges, so no repair step was needed.
- **Validation:** units consistent across cities; PM2.5 never exceeds PM10; Kanpur and Lucknow return distinct grid cells (26.4/80.3 vs 26.8/80.9, only 1% identical hours, though PM2.5 correlates at 0.95).
- **`us_aqi` vs PM2.5:** best agreement comes from the 2024 EPA PM2.5 table applied to a 24-hour average (92.7% of hours within 10 points; mean absolute difference 4.4). No hour has `us_aqi` far *below* the PM2.5-implied value. 770 hours (2.37%) are far *above* it, consistent with another pollutant dominating the index. This averaging behaviour is inferred from the data, not taken from documentation.
- **Visualizations** (`outputs/figures/`): city ranking, hour-of-day heatmap, daily time series, weather vs PM2.5, weather correlation by city, AQI category mix, `us_aqi` validation.

## 6. Database

`dim_city` (city_id PK) · `aqi_categories` (category PK) · `air_quality_hourly` (PK city_id+ts; FKs to both) · `weather_hourly` (PK city_id+ts; FK to dim_city). Timestamps are IST local time. Loading is idempotent: re-running drops and recreates everything inside one transaction (a failure leaves the database unchanged).

## 7. Findings

Figures below are from the pipeline outputs; query-based insights are marked TODO until `query_results.txt` is reviewed.

**Which cities.** Mean PM2.5 over the window: Delhi 79.7 µg/m³ (77% of hours above AQI 150), Patna 61.5, Lucknow 60.7, Kolkata 58.6, Kanpur 54.4, Chandigarh 48.5, Mumbai 45.9; the cleanest are Bengaluru (21.5) and Chennai (23.3). All 15 cities exceed the WHO 24-hour guideline of 15 µg/m³ on average.
**The metric matters:** Mumbai and Chennai look worse on `us_aqi` than their PM2.5 suggests (Mumbai: 47% of hours above AQI 150 with a mean PM2.5 of 45.9). Cause: TODO (check Mumbai/Chennai pollutant averages; likely PM10, ozone, or coarse-grid coastal effects).

**When, hour of day.** Gangetic-plain cities (Delhi, Patna, Lucknow, Kanpur, Kolkata, Chandigarh) are worst from late evening to early morning and cleanest in mid-afternoon. Delhi peaks around 21:00–23:00 and dips around 12:00–16:00. Mumbai is the exception, peaking in the afternoon. Advisory implication: warn for evening through early morning; mid-afternoon is the safest outdoor window. TODO: confirm with Q3.

**When, time of year.** PM2.5 rises sharply and together across Delhi, Lucknow, Kanpur and Patna in early November, with the highest daily means 3–8 days *after* Diwali (8 Nov 2026; Delhi ~175, Patna ~178, Kolkata ~195 around Nov 11–15). The data shows a post-monsoon surge that starts before Diwali, so it cannot attribute the peak to Diwali itself. TODO: confirm with Q4 (7-day average).

**Weather.** TODO: wind (Q5), rain (Q6), humidity (figure 4) and the correlation heatmap (figure 5).

### Query summary

| Query | Question | Techniques |
|---|---|---|
| Q1 | Cities ranked by days of unhealthy air (daily AQI ≥ 151) | CTE, LEFT JOIN, RANK |
| Q2 | Share of days in each AQI category, with health advice | CTE, range JOIN, SUM OVER |
| Q3 | Worst and best hour of the day per city | CTE, ROW_NUMBER ×2 |
| Q4 | 7-day moving average PM2.5 (seasonal trend) | Window frame |
| Q5 | Effect of wind, adjusted for each city's baseline | JOIN, CTE, HAVING |
| Q6 | Rainy vs dry days | CTE, JOIN, CASE, HAVING |

TODO: add one-line results per query from `outputs/query_results.txt`.

## 8. Limitations

- **Modelled, not measured.** Air quality is CAMS model output, not sensor readings. For India it comes from the global model (~45 km grid, 3-hourly, interpolated to hourly), so city values are regional averages and hour-level peaks should be read as broad windows. Coastal cells (Mumbai, Chennai) blend land and sea.
- **Nearby cities are not independent** (e.g. Kanpur/Lucknow, ~70 km apart, correlate at 0.95).
- **Short window (91 days).** It mixes monsoon and post-monsoon, so means are window-specific and not annual averages; the 24-hour standards are used as reference lines only.
- **US AQI scale**, not India's CPCB index. `us_aqi` is smoothed over 24 hours, so hourly analyses use `pm2_5` directly.
- **Association, not causation.** Weather relationships are correlations; season and weather are entangled.
- Weather and air quality grids differ slightly for the same city.
