"""extract.py - download raw hourly data from Open-Meteo and save it untouched.

For each of the 15 cities, makes one call to each API and writes the
unmodified JSON response to data/raw/:

    data/raw/air_<city>.json       Air Quality API (CAMS model data)
    data/raw/weather_<city>.json   Historical Weather API (ERA5 reanalysis)
    data/raw/_manifest.json        request params + fetch time per file

Behaviour
- Skip-if-exists: files already on disk are NOT re-fetched.
- --force re-fetches everything (or only the cities given with --cities).
- Retries with backoff on network errors, HTTP 429 and 5xx.
- Structural validation before saving (variables present, equal lengths,
  expected hour count, +05:30 UTC offset). Bad responses are not saved.
- Prints a report (rows, grid cell returned, null counts) at the end.

Usage
    python extract.py
    python extract.py --force
    python extract.py --cities Delhi Kanpur --force
"""
import argparse
import json
import logging
import sys
import time
from datetime import datetime, timezone

import requests

import config

log = logging.getLogger("extract")

APIS = {
    "air": {"url": config.AIR_URL, "variables": config.AIR_VARS},
    "weather": {"url": config.WEATHER_URL, "variables": config.WEATHER_VARS},
}

MAX_RETRIES = 5
TIMEOUT_SECONDS = 60
PAUSE_BETWEEN_CALLS = 1.0  # polite delay; free tier allows far more


class ExtractError(Exception):
    """Raised when a city/API combination cannot be fetched or validated."""


# ------------------------------------------------------------ helpers
def raw_path(api: str, city: dict):
    return config.RAW_DIR / f"{api}_{config.slugify(city['city'])}.json"


def build_params(api: str, city: dict) -> dict:
    """Request parameters. No unit overrides -> API default units."""
    return {
        "latitude": city["latitude"],
        "longitude": city["longitude"],
        "start_date": config.START_DATE.isoformat(),
        "end_date": config.END_DATE.isoformat(),
        "hourly": ",".join(APIS[api]["variables"]),
        "timezone": config.TIMEZONE,
    }


def fetch_json(session: requests.Session, url: str, params: dict) -> dict:
    """GET with retries. Non-retryable 4xx errors fail immediately."""
    last_error = "unknown error"
    for attempt in range(1, MAX_RETRIES + 1):
        wait = 2 ** attempt  # 2, 4, 8, 16, 32 s
        try:
            resp = session.get(url, params=params, timeout=TIMEOUT_SECONDS)
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_error = f"network error: {exc}"
        else:
            if resp.status_code == 200:
                try:
                    return resp.json()
                except ValueError as exc:
                    raise ExtractError(f"response was not valid JSON: {exc}")

            reason = resp.text[:300]
            try:
                reason = resp.json().get("reason", reason)
            except ValueError:
                pass

            if resp.status_code == 429 or resp.status_code >= 500:
                last_error = f"HTTP {resp.status_code}: {reason}"
                if resp.status_code == 429:
                    wait = max(wait, 30 * attempt)  # rate limited: back off longer
            else:
                # 400 etc. = bad parameters/dates. Retrying will not help.
                raise ExtractError(f"HTTP {resp.status_code}: {reason}")

        if attempt < MAX_RETRIES:
            log.warning("attempt %d/%d failed (%s); retrying in %ds",
                        attempt, MAX_RETRIES, last_error, wait)
            time.sleep(wait)

    raise ExtractError(f"gave up after {MAX_RETRIES} attempts ({last_error})")


def validate_payload(api: str, payload: dict) -> list:
    """Hard problems raise ExtractError; soft problems are returned as warnings."""
    warnings = []

    if payload.get("error"):
        raise ExtractError(f"API error: {payload.get('reason')}")

    hourly = payload.get("hourly")
    if not hourly or "time" not in hourly:
        raise ExtractError("response has no hourly.time block")

    n = len(hourly["time"])
    for var in APIS[api]["variables"]:
        if var not in hourly:
            raise ExtractError(f"variable '{var}' missing from response "
                               f"(check the parameter name)")
        if len(hourly[var]) != n:
            raise ExtractError(f"variable '{var}' has {len(hourly[var])} values "
                               f"but time has {n}")

    if n != config.EXPECTED_HOURS:
        warnings.append(f"expected {config.EXPECTED_HOURS} hourly rows, got {n}")

    offset = payload.get("utc_offset_seconds")
    if offset != config.EXPECTED_UTC_OFFSET_SECONDS:
        warnings.append(f"utc_offset_seconds is {offset}, expected "
                        f"{config.EXPECTED_UTC_OFFSET_SECONDS} (Asia/Kolkata)")

    return warnings


def summarize(api: str, city: dict, payload: dict) -> dict:
    hourly = payload["hourly"]
    times = hourly["time"]
    nulls = {v: sum(1 for x in hourly[v] if x is None) for v in APIS[api]["variables"]}
    return {
        "api": api,
        "city": city["city"],
        "rows": len(times),
        "first": times[0] if times else None,
        "last": times[-1] if times else None,
        "grid_lat": payload.get("latitude"),
        "grid_lon": payload.get("longitude"),
        "nulls": nulls,
        "units": payload.get("hourly_units", {}),
    }


def write_json_atomic(path, obj):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    tmp.replace(path)


def update_manifest(entries: dict):
    path = config.RAW_DIR / "_manifest.json"
    manifest = {}
    if path.exists():
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            manifest = {}
    manifest.update(entries)
    write_json_atomic(path, manifest)


# ------------------------------------------------------------- report
def print_report(summaries: list, failures: list, fetched: int, skipped: int):
    print("\n" + "=" * 92)
    print(f"EXTRACTION REPORT   window: {config.START_DATE} -> {config.END_DATE}   "
          f"timezone: {config.TIMEZONE}   expected rows/file: {config.EXPECTED_HOURS}")
    print("=" * 92)
    print(f"{'api':<8}{'city':<12}{'status':<9}{'rows':>6}  {'grid_lat':>9}{'grid_lon':>10}"
          f"  {'null cells':>10}")
    print("-" * 92)
    for s in summaries:
        total_nulls = sum(s["nulls"].values())
        print(f"{s['api']:<8}{s['city']:<12}{s['status']:<9}{s['rows']:>6}  "
              f"{s['grid_lat']:>9.3f}{s['grid_lon']:>10.3f}  {total_nulls:>10}")

    with_nulls = [s for s in summaries if sum(s["nulls"].values()) > 0]
    if with_nulls:
        print("\nNull counts by variable (only files with nulls):")
        for s in with_nulls:
            detail = ", ".join(f"{k}={v}" for k, v in s["nulls"].items() if v)
            print(f"  {s['api']}/{s['city']}: {detail}")

    for api in ("air", "weather"):
        first = next((s for s in summaries if s["api"] == api), None)
        if first:
            print(f"\nUnits returned by {api} API: {first['units']}")

    print(f"\nFetched: {fetched}   Skipped (already on disk): {skipped}   "
          f"Failed: {len(failures)}")
    for api, city, msg in failures:
        print(f"  FAILED {api}/{city}: {msg}")


# --------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description="Extract Open-Meteo data to data/raw/")
    parser.add_argument("--force", action="store_true",
                        help="re-fetch even if the raw file already exists")
    parser.add_argument("--cities", nargs="+", metavar="CITY",
                        help="only process these cities (default: all 15)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%H:%M:%S")

    cities = config.CITIES
    if args.cities:
        wanted = {c.lower() for c in args.cities}
        known = {c["city"].lower() for c in config.CITIES}
        unknown = wanted - known
        if unknown:
            parser.error(f"unknown city name(s): {', '.join(sorted(unknown))}")
        cities = [c for c in config.CITIES if c["city"].lower() in wanted]

    config.RAW_DIR.mkdir(parents=True, exist_ok=True)

    session = requests.Session()
    session.headers.update({"User-Agent": "university-aqi-etl-project/1.0"})

    summaries, failures, manifest_updates = [], [], {}
    fetched = skipped = 0

    for city in cities:
        for api in ("air", "weather"):
            path = raw_path(api, city)
            payload, status = None, None

            if path.exists() and not args.force:
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                    for w in validate_payload(api, payload):
                        log.warning("%s/%s (cached file): %s", api, city["city"], w)
                    status = "skipped"
                    skipped += 1
                except (ValueError, ExtractError) as exc:
                    log.warning("%s/%s: existing file is unusable (%s); re-fetching",
                                api, city["city"], exc)
                    payload = None

            if payload is None:
                params = build_params(api, city)
                try:
                    log.info("fetching %s for %s ...", api, city["city"])
                    payload = fetch_json(session, APIS[api]["url"], params)
                    for w in validate_payload(api, payload):
                        log.warning("%s/%s: %s", api, city["city"], w)
                except ExtractError as exc:
                    log.error("%s/%s FAILED: %s", api, city["city"], exc)
                    failures.append((api, city["city"], str(exc)))
                    time.sleep(PAUSE_BETWEEN_CALLS)
                    continue

                write_json_atomic(path, payload)  # raw response, untouched
                manifest_updates[f"{api}/{config.slugify(city['city'])}"] = {
                    "file": path.name,
                    "url": APIS[api]["url"],
                    "params": params,
                    "fetched_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                    "rows": len(payload["hourly"]["time"]),
                    "grid_latitude": payload.get("latitude"),
                    "grid_longitude": payload.get("longitude"),
                }
                status = "fetched"
                fetched += 1
                time.sleep(PAUSE_BETWEEN_CALLS)

            summary = summarize(api, city, payload)
            summary["status"] = status
            summaries.append(summary)

    if manifest_updates:
        update_manifest(manifest_updates)

    print_report(summaries, failures, fetched, skipped)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
