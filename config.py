"""config.py - single source of truth for the ETL pipeline.

Both APIs use the SAME start/end dates so the air quality and weather
windows line up exactly. Units are left at the API defaults (see README).
"""
import os
from datetime import date, timedelta
from pathlib import Path

try:  # optional: load DATABASE_URL from a local .env file
    from dotenv import load_dotenv

    load_dotenv(Path(__file__).resolve().parent / ".env")
except ImportError:
    pass

# ---------------------------------------------------------------- paths
BASE_DIR = Path(__file__).resolve().parent
RAW_DIR = BASE_DIR / "data" / "raw"
CLEAN_DIR = BASE_DIR / "data" / "clean"
FIG_DIR = BASE_DIR / "outputs" / "figures"

# ---------------------------------------------------------- date window
# ERA5 (historical weather) lags real time by ~5 days. Today is 2026-12-02,
# so we stop at 2026-11-26 to avoid trailing nulls in the weather data.
END_DATE = date(2026, 11, 26)
WINDOW_DAYS = 90
START_DATE = END_DATE - timedelta(days=WINDOW_DAYS)  # 2026-08-28 (inclusive window)
EXPECTED_HOURS = ((END_DATE - START_DATE).days + 1) * 24  # rows per city per API

TIMEZONE = "Asia/Kolkata"  # always request local time; UTC offset = +05:30
EXPECTED_UTC_OFFSET_SECONDS = 19800

# ------------------------------------------------------------------ APIs
AIR_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
WEATHER_URL = "https://archive-api.open-meteo.com/v1/archive"

# Open-Meteo parameter names (API names, not our column names)
AIR_VARS = [
    "pm2_5",
    "pm10",
    "nitrogen_dioxide",
    "ozone",
    "sulphur_dioxide",
    "carbon_monoxide",
    "us_aqi",
]
WEATHER_VARS = [
    "temperature_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "precipitation",
]

# ---------------------------------------------------------------- cities
CITIES = [
    {"city": "Delhi",      "state": "Delhi",          "latitude": 28.6139, "longitude": 77.2090, "region": "North"},
    {"city": "Mumbai",     "state": "Maharashtra",    "latitude": 19.0760, "longitude": 72.8777, "region": "West"},
    {"city": "Kolkata",    "state": "West Bengal",    "latitude": 22.5726, "longitude": 88.3639, "region": "East"},
    {"city": "Chennai",    "state": "Tamil Nadu",     "latitude": 13.0827, "longitude": 80.2707, "region": "South"},
    {"city": "Bengaluru",  "state": "Karnataka",      "latitude": 12.9716, "longitude": 77.5946, "region": "South"},
    {"city": "Hyderabad",  "state": "Telangana",      "latitude": 17.3850, "longitude": 78.4867, "region": "South"},
    {"city": "Pune",       "state": "Maharashtra",    "latitude": 18.5204, "longitude": 73.8567, "region": "West"},
    {"city": "Ahmedabad",  "state": "Gujarat",        "latitude": 23.0225, "longitude": 72.5714, "region": "West"},
    {"city": "Lucknow",    "state": "Uttar Pradesh",  "latitude": 26.8467, "longitude": 80.9462, "region": "North"},
    {"city": "Patna",      "state": "Bihar",          "latitude": 25.5941, "longitude": 85.1376, "region": "East"},
    {"city": "Jaipur",     "state": "Rajasthan",      "latitude": 26.9124, "longitude": 75.7873, "region": "North"},
    {"city": "Kanpur",     "state": "Uttar Pradesh",  "latitude": 26.4499, "longitude": 80.3319, "region": "North"},
    {"city": "Chandigarh", "state": "Chandigarh",     "latitude": 30.7333, "longitude": 76.7794, "region": "North"},
    {"city": "Guwahati",   "state": "Assam",          "latitude": 26.1445, "longitude": 91.7362, "region": "Northeast"},
    {"city": "Bhopal",     "state": "Madhya Pradesh", "latitude": 23.2599, "longitude": 77.4126, "region": "Central"},
]


def slugify(name: str) -> str:
    return name.strip().lower().replace(" ", "_")


# -------------------------------------------------------------- database
# Set DATABASE_URL in .env, e.g.
# postgresql+psycopg2://etl_user:your_password@localhost:5432/air_quality_etl
DATABASE_URL = os.getenv("DATABASE_URL")
