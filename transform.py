"""transform.py - check, standardize, validate and visualize the raw data.

Reads   data/raw/*.json                      (written by extract.py)
Writes  data/clean/dim_city.csv
        data/clean/aqi_categories.csv
        data/clean/air_quality_hourly.csv
        data/clean/weather_hourly.csv
        data/clean/aqi_disagreements.csv     (rows where us_aqi and PM2.5 disagree)
        outputs/validation_report.json
        outputs/figures/*.png

Steps
 1. Parse raw JSON -> one DataFrame per API, standardized column names.
 2. Check: no nulls, no duplicate city/hour rows, 2,184 hours per city, values in
    plausible ranges. (The source data arrived complete, so nothing needs repairing;
    the script stops with a clear message if a future download is not.)
 3. Standardize: city_id surrogate key, wind_bucket, aqi_category.
 4. Validate: units, PM2.5 <= PM10, us_aqi vs PM2.5, Kanpur vs Lucknow, shared grid cells.
 5. Visualize: 7 figures answering the business questions.

Usage:  python transform.py            (add --no-plots to skip figures)
"""
import argparse
import json
import sys

import matplotlib

matplotlib.use("Agg")  # no GUI windows; write PNGs only
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import seaborn as sns  # noqa: E402

import config  # noqa: E402

# Windows consoles can choke on characters like the micro sign / degree sign.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# ====================================================== constants / rules
AIR_RENAME = {
    "pm2_5": "pm2_5", "pm10": "pm10", "nitrogen_dioxide": "no2", "ozone": "o3",
    "sulphur_dioxide": "so2", "carbon_monoxide": "co", "us_aqi": "us_aqi",
}
WEATHER_RENAME = {
    "temperature_2m": "temp_c", "relative_humidity_2m": "humidity",
    "wind_speed_10m": "wind_speed", "precipitation": "precipitation",
}
AIR_VALUE_COLS = list(AIR_RENAME.values())
WEATHER_VALUE_COLS = list(WEATHER_RENAME.values())

# Plausibility limits used by the data checks.
VALID_RANGES = {
    "pm2_5": (0, 1000), "pm10": (0, 2000), "no2": (0, 1000), "o3": (0, 1000),
    "so2": (0, 2000), "co": (0, 50000), "us_aqi": (0, 500),
    "temp_c": (-10, 55), "humidity": (0, 100), "wind_speed": (0, 200),
    "precipitation": (0, 200),
}

# US AQI scale (the API's us_aqi is on the US EPA scale, not India's CPCB NAQI)
AQI_CATEGORIES = pd.DataFrame(
    [
        ("Good", 0, 50, "Air quality is satisfactory; no precautions needed."),
        ("Moderate", 51, 100, "Acceptable; unusually sensitive people should consider limiting prolonged outdoor exertion."),
        ("Unhealthy for Sensitive Groups", 101, 150, "Children, older adults and people with heart or lung disease should reduce prolonged outdoor exertion."),
        ("Unhealthy", 151, 200, "Everyone may begin to experience health effects; sensitive groups should avoid outdoor exertion."),
        ("Very Unhealthy", 201, 300, "Health alert: everyone should avoid prolonged outdoor exertion; sensitive groups should stay indoors."),
        ("Hazardous", 301, 500, "Emergency conditions: everyone should avoid outdoor activity; issue a public health advisory."),
    ],
    columns=["category", "min_aqi", "max_aqi", "health_advice"],
)
AQI_COLORS = ["#00e400", "#ffff00", "#ff7e00", "#ff0000", "#8f3f97", "#7e0023"]

# Wind buckets in km/h (API default unit): Calm <5, Light 5-<15, Moderate 15-<25, Strong >=25
WIND_BINS = [0, 5, 15, 25, np.inf]
WIND_LABELS = ["Calm", "Light", "Moderate", "Strong"]
HUMIDITY_BINS = [0, 40, 60, 80, 100.01]
HUMIDITY_LABELS = ["<40%", "40-60%", "60-80%", ">=80%"]

# EPA PM2.5 breakpoints: (conc_low, conc_high, aqi_low, aqi_high). The EPA revised the
# PM2.5 table in 2024, and the averaging the API applies is not something we assume,
# so the validation tests both tables, with hourly and 24 h-average concentrations.
PM25_BREAKPOINTS = {
    "epa_2012": [(0.0, 12.0, 0, 50), (12.1, 35.4, 51, 100), (35.5, 55.4, 101, 150),
                 (55.5, 150.4, 151, 200), (150.5, 250.4, 201, 300),
                 (250.5, 350.4, 301, 400), (350.5, 500.4, 401, 500)],
    "epa_2024": [(0.0, 9.0, 0, 50), (9.1, 35.4, 51, 100), (35.5, 55.4, 101, 150),
                 (55.5, 125.4, 151, 200), (125.5, 225.4, 201, 300),
                 (225.5, 325.4, 301, 500)],
}
STRONG_DISAGREEMENT_POINTS = 50  # roughly one full AQI category

DIWALI_2026 = pd.Timestamp("2026-11-08")  # please double-check this date
WHO_PM25_24H = 15   # ug/m3, WHO 2021 24-hour guideline
INDIA_PM25_24H = 60  # ug/m3, India NAAQS 24-hour standard

report = {}


# ================================================================ loading
def load_raw():
    """Parse every raw JSON file. Returns (air_df, weather_df, meta)."""
    air_frames, weather_frames, meta = [], [], {}
    for city_id, city in enumerate(config.CITIES, start=1):
        for api, frames, rename in (("air", air_frames, AIR_RENAME),
                                    ("weather", weather_frames, WEATHER_RENAME)):
            path = config.RAW_DIR / f"{api}_{config.slugify(city['city'])}.json"
            if not path.exists():
                sys.exit(f"Missing raw file {path}. Run extract.py first.")
            payload = json.loads(path.read_text(encoding="utf-8"))
            hourly = payload["hourly"]
            df = pd.DataFrame({"ts": pd.to_datetime(hourly["time"])})  # IST local time, naive
            for api_name, col in rename.items():
                df[col] = hourly[api_name]
            df.insert(0, "city_id", city_id)
            frames.append(df)
            meta[(api, city["city"])] = {
                "grid_lat": payload.get("latitude"),
                "grid_lon": payload.get("longitude"),
                "units": payload.get("hourly_units", {}),
            }
    return (pd.concat(air_frames, ignore_index=True),
            pd.concat(weather_frames, ignore_index=True), meta)


def check_units(meta):
    """Record the units the APIs returned; wind must be km/h (our buckets assume it)."""
    out = {}
    for api in ("air", "weather"):
        per_city = {json.dumps(m["units"], sort_keys=True, ensure_ascii=False)
                    for (a, _), m in meta.items() if a == api}
        out[api] = json.loads(next(iter(per_city)))
        out[f"{api}_units_consistent_across_cities"] = len(per_city) == 1
    wind_unit = out["weather"].get("wind_speed_10m")
    if wind_unit != "km/h":
        sys.exit(f"Wind speed unit is {wind_unit!r}, expected 'km/h'. "
                 f"wind_bucket thresholds would be wrong.")
    report["units_returned_by_api"] = out


# ============================================================ data checks
def check_frame(df, value_cols, name):
    """Confirm the frame is complete and plausible; stop with a clear message if not."""
    n_cities = len(config.CITIES)
    problems = []

    non_numeric = [c for c in value_cols if not pd.api.types.is_numeric_dtype(df[c])]
    if non_numeric:
        problems.append(f"non-numeric columns: {non_numeric}")
    numeric_cols = [c for c in value_cols if c not in non_numeric]

    nulls = {c: int(df[c].isna().sum()) for c in value_cols if df[c].isna().any()}
    if nulls:
        problems.append(f"null values: {nulls}")

    n_dups = int(df.duplicated(["city_id", "ts"]).sum())
    if n_dups:
        problems.append(f"{n_dups} duplicate city/hour rows")

    per_city = df.groupby("city_id").size()
    if len(per_city) != n_cities or (per_city != config.EXPECTED_HOURS).any():
        problems.append(f"expected {config.EXPECTED_HOURS} hours for each of {n_cities} cities, "
                        f"got {per_city.to_dict()}")

    out_of_range = {}
    for c in numeric_cols:
        lo, hi = VALID_RANGES[c]
        n = int(((df[c] < lo) | (df[c] > hi)).sum())
        if n:
            out_of_range[c] = n
    if out_of_range:
        problems.append(f"values outside plausible range: {out_of_range}")

    if problems:
        sys.exit(f"{name}: data check FAILED: " + "; ".join(problems))

    report[name] = {"rows": int(len(df)), "cities": n_cities,
                    "hours_per_city": config.EXPECTED_HOURS,
                    "nulls": 0, "duplicate_city_hour_rows": 0, "values_out_of_range": 0,
                    "result": "passed"}
    return df.sort_values(["city_id", "ts"]).reset_index(drop=True)


# ======================================================= standardization
def build_dim_city():
    rows = [{"city_id": i, "city": c["city"], "state": c["state"],
             "latitude": c["latitude"], "longitude": c["longitude"], "region": c["region"]}
            for i, c in enumerate(config.CITIES, start=1)]
    return pd.DataFrame(rows)


def add_aqi_category(air):
    air["us_aqi"] = air["us_aqi"].round().astype("Int64")
    bins = [-1] + AQI_CATEGORIES["max_aqi"].tolist()
    cat = pd.cut(air["us_aqi"].astype(float), bins=bins,
                 labels=AQI_CATEGORIES["category"].tolist(), right=True)
    air["aqi_category"] = cat.astype(object)
    return air


def add_wind_bucket(weather):
    weather["wind_bucket"] = pd.cut(weather["wind_speed"], bins=WIND_BINS, labels=WIND_LABELS,
                                    right=False, include_lowest=True).astype(object)
    return weather


# ============================================================ validation
def pm25_to_aqi(conc, breakpoints):
    """US EPA piecewise-linear AQI from PM2.5 concentration (truncated to 0.1)."""
    c = np.floor(np.asarray(conc, dtype=float) * 10 + 1e-9) / 10
    out = np.full(c.shape, np.nan)
    for lo, hi, ilo, ihi in breakpoints:
        m = (c >= lo) & (c <= hi)
        out[m] = (ihi - ilo) / (hi - lo) * (c[m] - lo) + ilo
    out[c > breakpoints[-1][1]] = 500
    return np.round(out)


def validate_air(air):
    # PM2.5 is a subset of PM10, so PM2.5 > PM10 signals a data problem
    both = air["pm2_5"].notna() & air["pm10"].notna()
    report["pm25_greater_than_pm10_rows"] = int((air.loc[both, "pm2_5"] > air.loc[both, "pm10"]).sum())

    # us_aqi vs PM2.5-implied AQI
    us = air["us_aqi"].astype(float).to_numpy()
    roll24 = air.groupby("city_id")["pm2_5"].transform(lambda s: s.rolling(24, min_periods=18).mean())
    variants = {}
    for bp_name, bps in PM25_BREAKPOINTS.items():
        variants[f"{bp_name}_hourly_pm25"] = pm25_to_aqi(air["pm2_5"], bps)
        variants[f"{bp_name}_24h_avg_pm25"] = pm25_to_aqi(roll24, bps)

    results = {}
    for name, ref in variants.items():
        m = ~np.isnan(us) & ~np.isnan(ref)
        d = us[m] - ref[m]
        results[name] = {
            "rows_compared": int(m.sum()),
            "mean_abs_diff": round(float(np.abs(d).mean()), 2),
            "pct_within_10_points": round(float((np.abs(d) <= 10).mean() * 100), 1),
            "us_aqi_far_BELOW_pm25_aqi": int((d < -STRONG_DISAGREEMENT_POINTS).sum()),
            "us_aqi_far_ABOVE_pm25_aqi": int((d > STRONG_DISAGREEMENT_POINTS).sum()),
            "strong_disagreement_total": int((np.abs(d) > STRONG_DISAGREEMENT_POINTS).sum()),
        }
    best = min(results, key=lambda k: results[k]["mean_abs_diff"])

    summary = {
        "strong_disagreement_definition": f"|us_aqi - AQI implied by PM2.5| > {STRONG_DISAGREEMENT_POINTS} points",
        "note": ("us_aqi is the max over several pollutants, so it can legitimately sit ABOVE the "
                 "PM2.5-only AQI (e.g. ozone- or PM10-driven hours). Being far BELOW it is the "
                 "real red flag."),
        "variants_tested": results,
        "best_matching_variant": best,
    }
    ref = variants[best]
    d = us - ref
    mask = np.abs(d) > STRONG_DISAGREEMENT_POINTS
    flagged = air.loc[mask, ["city_id", "ts", "pm2_5", "pm10", "us_aqi"]].copy()
    flagged["aqi_from_pm25"] = ref[mask]
    flagged["diff"] = d[mask]
    valid = ~np.isnan(d)
    summary["strong_disagreement_pct_of_rows"] = round(float(mask.sum() / valid.sum() * 100), 2)
    summary["spearman_us_aqi_vs_pm25_aqi"] = round(float(
        pd.Series(us[valid]).corr(pd.Series(ref[valid]), method="spearman")), 4)
    report["us_aqi_vs_pm25_validation"] = summary
    return flagged, ref


def check_distinct_cities(air, meta, a="Kanpur", b="Lucknow"):
    ids = {c["city"]: i for i, c in enumerate(config.CITIES, start=1)}
    sa = air[air.city_id == ids[a]].set_index("ts")["pm2_5"]
    sb = air[air.city_id == ids[b]].set_index("ts")["pm2_5"]
    both = pd.concat([sa, sb], axis=1, keys=[a, b]).dropna()
    grid_a = (meta[("air", a)]["grid_lat"], meta[("air", a)]["grid_lon"])
    grid_b = (meta[("air", b)]["grid_lat"], meta[("air", b)]["grid_lon"])
    identical = float((both[a] == both[b]).mean() * 100) if len(both) else float("nan")
    res = {
        f"{a}_air_grid_cell": grid_a, f"{b}_air_grid_cell": grid_b,
        "same_grid_cell": grid_a == grid_b,
        "pm2_5_pearson_corr": round(float(both[a].corr(both[b])), 3) if len(both) else None,
        "pm2_5_mean_abs_diff": round(float((both[a] - both[b]).abs().mean()), 2) if len(both) else None,
        "pct_hours_identical_pm2_5": round(identical, 1),
    }
    res["distinct"] = bool(grid_a != grid_b and identical < 50)
    report["kanpur_vs_lucknow_check"] = res

    # same check for every pair of cities: do any share a grid cell?
    shared = {}
    for api in ("air", "weather"):
        cells = {}
        for (a_, city), m in meta.items():
            if a_ == api:
                cells.setdefault((m["grid_lat"], m["grid_lon"]), []).append(city)
        shared[api] = [v for v in cells.values() if len(v) > 1]
    report["cities_sharing_a_grid_cell"] = shared


# ============================================================ visualization
def savefig(fig, name):
    config.FIG_DIR.mkdir(parents=True, exist_ok=True)
    path = config.FIG_DIR / name
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)
    print(f"  saved {path.relative_to(config.BASE_DIR)}")


def make_figures(air, weather, dim_city, ref_aqi):
    sns.set_theme(style="whitegrid", context="notebook")
    a = air.merge(dim_city[["city_id", "city"]], on="city_id")
    a["us_aqi"] = a["us_aqi"].astype(float)
    m = a.merge(weather, on=["city_id", "ts"], how="inner")
    m["hour"] = m["ts"].dt.hour
    m["date"] = m["ts"].dt.normalize()
    m["pm25_rel"] = m["pm2_5"] / m.groupby("city")["pm2_5"].transform("mean")  # vs city's own mean
    m["rain"] = np.where(m["precipitation"] > 0, "Rain (>0 mm)", "Dry")
    m["humidity_bucket"] = pd.cut(m["humidity"], bins=HUMIDITY_BINS, labels=HUMIDITY_LABELS,
                                  right=False, include_lowest=True)
    order = a.groupby("city")["pm2_5"].mean().sort_values(ascending=False).index.tolist()

    # 1. which cities are most hazardous
    stats = a.groupby("city").agg(mean_pm25=("pm2_5", "mean"),
                                  pct_unhealthy=("us_aqi", lambda s: (s > 150).mean() * 100)).loc[order]
    fig, axes = plt.subplots(1, 2, figsize=(13, 6), sharey=True)
    sns.barplot(x=stats["mean_pm25"], y=stats.index, color="#c0392b", ax=axes[0])
    axes[0].axvline(WHO_PM25_24H, ls="--", c="green", label=f"WHO 24h guideline ({WHO_PM25_24H})")
    axes[0].axvline(INDIA_PM25_24H, ls="--", c="black", label=f"India NAAQS 24h ({INDIA_PM25_24H})")
    axes[0].set(title="Mean PM2.5 by city", xlabel="PM2.5 (ug/m3)", ylabel="")
    axes[0].legend(loc="lower right", fontsize=8)
    sns.barplot(x=stats["pct_unhealthy"], y=stats.index, color="#8f3f97", ax=axes[1])
    axes[1].set(title="% of hours with US AQI > 150 (Unhealthy or worse)", xlabel="% of hours", ylabel="")
    fig.suptitle(f"City ranking, {config.START_DATE} to {config.END_DATE}")
    savefig(fig, "01_city_ranking.png")

    # 2. when pollution peaks: hour of day
    pivot = m.groupby(["city", "hour"])["pm2_5"].mean().unstack().loc[order]
    fig, ax = plt.subplots(figsize=(12, 6))
    sns.heatmap(pivot, cmap="YlOrRd", cbar_kws={"label": "mean PM2.5 (ug/m3)"}, ax=ax)
    ax.set(title="When does PM2.5 peak? Mean by hour of day (IST)", xlabel="Hour of day", ylabel="")
    savefig(fig, "02_hour_of_day_heatmap.png")

    # 3. when pollution peaks: over time
    daily = m.groupby(["city", "date"])["pm2_5"].mean().reset_index()
    focus = order[:5] + [order[-1]]
    fig, ax = plt.subplots(figsize=(12, 5.5))
    sns.lineplot(data=daily[daily["city"].isin(focus)], x="date", y="pm2_5", hue="city",
                 hue_order=focus, ax=ax)
    if config.START_DATE <= DIWALI_2026.date() <= config.END_DATE:
        ax.axvline(DIWALI_2026, ls=":", c="black")
        ax.text(DIWALI_2026, ax.get_ylim()[1] * 0.95, " Diwali (8 Nov)", va="top", fontsize=9)
    ax.set(title="Daily mean PM2.5: five most polluted cities and the cleanest",
           xlabel="", ylabel="PM2.5 (ug/m3)")
    savefig(fig, "03_daily_pm25_timeseries.png")

    # 4. weather conditions (relative to each city's own mean, so city size/baseline cancels out)
    fig, axes = plt.subplots(1, 3, figsize=(15, 5), sharey=True)
    sns.boxplot(data=m, x="wind_bucket", y="pm25_rel", order=WIND_LABELS, showfliers=False,
                color="#7fb3d5", ax=axes[0])
    axes[0].set(title="Wind (Calm <5, Light 5-15, Mod. 15-25, Strong >=25 km/h)", xlabel="", ylabel="PM2.5 / city mean")
    sns.boxplot(data=m, x="rain", y="pm25_rel", order=["Dry", "Rain (>0 mm)"], showfliers=False,
                color="#7fb3d5", ax=axes[1])
    axes[1].set(title="Rain in the hour", xlabel="", ylabel="")
    sns.boxplot(data=m, x="humidity_bucket", y="pm25_rel", order=HUMIDITY_LABELS, showfliers=False,
                color="#7fb3d5", ax=axes[2])
    axes[2].set(title="Relative humidity", xlabel="", ylabel="")
    for ax in axes:
        ax.axhline(1, ls="--", c="grey", lw=1)
    fig.suptitle("Which weather conditions go with worse air? (1.0 = the city's own average)")
    savefig(fig, "04_weather_vs_pm25.png")

    # 5. per-city correlation with weather
    wcols = ["temp_c", "humidity", "wind_speed", "precipitation"]
    corr = pd.DataFrame({city: g[wcols].corrwith(g["pm2_5"], method="spearman")
                         for city, g in m.groupby("city")}).T.loc[order]
    fig, ax = plt.subplots(figsize=(7, 7))
    sns.heatmap(corr, annot=True, fmt=".2f", cmap="RdBu_r", center=0, vmin=-0.8, vmax=0.8, ax=ax)
    ax.set(title="Spearman correlation: hourly PM2.5 vs weather", ylabel="")
    savefig(fig, "05_weather_correlation_by_city.png")

    # 6. AQI category mix
    ct = (pd.crosstab(a["city"], a["aqi_category"], normalize="index") * 100)
    ct = ct.reindex(columns=AQI_CATEGORIES["category"].tolist(), fill_value=0).loc[order[::-1]]
    fig, ax = plt.subplots(figsize=(11, 6))
    ct.plot(kind="barh", stacked=True, color=AQI_COLORS, ax=ax, width=0.8)
    ax.set(title="Share of hours in each US AQI category", xlabel="% of hours", ylabel="")
    ax.legend(bbox_to_anchor=(1.01, 1), loc="upper left", fontsize=8)
    savefig(fig, "06_aqi_category_mix.png")

    # 7. validation scatter: us_aqi vs AQI implied by PM2.5
    us = air["us_aqi"].astype(float).to_numpy()
    ok = ~np.isnan(us) & ~np.isnan(ref_aqi)
    fig, ax = plt.subplots(figsize=(6.5, 6))
    hb = ax.hexbin(ref_aqi[ok], us[ok], gridsize=50, mincnt=1, bins="log", cmap="viridis")
    ax.plot([0, 500], [0, 500], c="red", lw=1, label="y = x")
    ax.set(xlabel="AQI implied by PM2.5 alone", ylabel="API us_aqi",
           title="Validation: us_aqi vs PM2.5-implied AQI")
    ax.legend()
    fig.colorbar(hb, ax=ax, label="hours (log)")
    savefig(fig, "07_us_aqi_validation.png")

    return stats


# ==================================================================== main
def main():
    parser = argparse.ArgumentParser(description="Check, standardize, validate and visualize raw data")
    parser.add_argument("--no-plots", action="store_true", help="skip figure generation")
    args = parser.parse_args()

    config.CLEAN_DIR.mkdir(parents=True, exist_ok=True)
    (config.BASE_DIR / "outputs").mkdir(exist_ok=True)

    print("Loading raw files ...")
    air_raw, weather_raw, meta = load_raw()
    check_units(meta)

    print("Checking data ...")
    air = check_frame(air_raw, AIR_VALUE_COLS, "air_quality_checks")
    weather = check_frame(weather_raw, WEATHER_VALUE_COLS, "weather_checks")

    print("Standardizing ...")
    dim_city = build_dim_city()
    air = add_aqi_category(air)
    weather = add_wind_bucket(weather)

    print("Validating ...")
    flagged, ref_aqi = validate_air(air)
    check_distinct_cities(air, meta)

    # ---- save clean tables (column order matches the Postgres schema)
    air_out = air[["city_id", "ts", "pm2_5", "pm10", "no2", "o3", "so2", "co", "us_aqi", "aqi_category"]]
    weather_out = weather[["city_id", "ts", "temp_c", "humidity", "wind_speed", "wind_bucket", "precipitation"]]
    fmt = "%Y-%m-%d %H:%M:%S"
    dim_city.to_csv(config.CLEAN_DIR / "dim_city.csv", index=False)
    AQI_CATEGORIES.to_csv(config.CLEAN_DIR / "aqi_categories.csv", index=False)
    air_out.to_csv(config.CLEAN_DIR / "air_quality_hourly.csv", index=False, date_format=fmt)
    weather_out.to_csv(config.CLEAN_DIR / "weather_hourly.csv", index=False, date_format=fmt)
    flagged = flagged.merge(dim_city[["city_id", "city"]], on="city_id")
    flagged.to_csv(config.CLEAN_DIR / "aqi_disagreements.csv", index=False, date_format=fmt)
    report["output_row_counts"] = {"dim_city": len(dim_city), "aqi_categories": len(AQI_CATEGORIES),
                                   "air_quality_hourly": len(air_out), "weather_hourly": len(weather_out),
                                   "aqi_disagreement_rows": int(len(flagged))}
    report["us_aqi_vs_pm25_validation"]["strong_disagreement_by_city"] = (
        flagged["city"].value_counts().to_dict())

    stats = None
    if not args.no_plots:
        print("Plotting ...")
        stats = make_figures(air_out, weather_out, dim_city, ref_aqi)

    report_path = config.BASE_DIR / "outputs" / "validation_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False,
                                      default=lambda o: o.item() if hasattr(o, "item") else str(o)),
                           encoding="utf-8")

    print("\n" + "=" * 80)
    print("VALIDATION REPORT")
    print("=" * 80)
    print(json.dumps(report, indent=2, ensure_ascii=False,
                     default=lambda o: o.item() if hasattr(o, "item") else str(o)))
    if stats is not None:
        print("\nCity ranking (mean PM2.5, % hours AQI > 150):")
        print(stats.round(1).to_string())
    print(f"\nSaved clean CSVs to {config.CLEAN_DIR} and report to {report_path}")


if __name__ == "__main__":
    main()
