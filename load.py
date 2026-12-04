"""load.py - load the clean CSVs into PostgreSQL.

Idempotent: schema.sql drops and recreates all four tables, then the CSVs are
inserted. Everything runs in ONE transaction, so if anything fails the database
is left exactly as it was before (no half-loaded state). Safe to re-run.

Reads   data/clean/*.csv   (written by transform.py)
        schema.sql
Needs   DATABASE_URL in .env (see .env.example)

Usage:  python load.py
"""
import sys

import pandas as pd
from sqlalchemy import create_engine, text
from sqlalchemy.exc import OperationalError, SQLAlchemyError

import config

SCHEMA_FILE = config.BASE_DIR / "schema.sql"

# load order matters: parents before children (foreign keys)
TABLES = [
    ("dim_city", "dim_city.csv", []),
    ("aqi_categories", "aqi_categories.csv", []),
    ("air_quality_hourly", "air_quality_hourly.csv", ["ts"]),
    ("weather_hourly", "weather_hourly.csv", ["ts"]),
]


def read_csv(filename, date_cols):
    path = config.CLEAN_DIR / filename
    if not path.exists():
        sys.exit(f"Missing {path}. Run transform.py first.")
    df = pd.read_csv(path, parse_dates=date_cols)
    # Postgres drivers want None, not NaN/NA, for NULL
    return df.astype(object).where(df.notna(), None)


def main():
    if not config.DATABASE_URL:
        sys.exit("DATABASE_URL is not set. Copy .env.example to .env and fill it in.")
    if not SCHEMA_FILE.exists():
        sys.exit(f"Missing {SCHEMA_FILE}")

    engine = create_engine(config.DATABASE_URL)
    print("Target database:", engine.url.render_as_string(hide_password=True))

    frames = {table: read_csv(csv, dates) for table, csv, dates in TABLES}
    print("CSV rows:", {t: len(df) for t, df in frames.items()})

    try:
        with engine.begin() as conn:  # single transaction: commit on success, rollback on error
            print("Recreating schema ...")
            conn.exec_driver_sql(SCHEMA_FILE.read_text(encoding="utf-8"))

            for table, _, _ in TABLES:
                df = frames[table]
                df.to_sql(table, conn, if_exists="append", index=False,
                          method="multi", chunksize=2000)
                print(f"  loaded {len(df):>6} rows into {table}")

            conn.execute(text("ANALYZE"))

            # ---- verification, still inside the transaction ----
            print("\nVerifying ...")
            problems = []
            for table, _, _ in TABLES:
                n = conn.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar()
                expected = len(frames[table])
                status = "OK" if n == expected else "MISMATCH"
                print(f"  {table:<20} db={n:>6}  csv={expected:>6}  {status}")
                if n != expected:
                    problems.append(f"{table}: db has {n}, csv has {expected}")

            span = conn.execute(text(
                "SELECT MIN(ts), MAX(ts), COUNT(DISTINCT city_id) FROM air_quality_hourly")).one()
            print(f"  air_quality_hourly spans {span[0]} -> {span[1]} across {span[2]} cities")

            both = conn.execute(text(
                "SELECT COUNT(*) FROM air_quality_hourly a "
                "JOIN weather_hourly w USING (city_id, ts)")).scalar()
            print(f"  hours present in BOTH air and weather tables: {both}")
            if both != len(frames["air_quality_hourly"]):
                problems.append("air and weather tables do not line up hour for hour")

            if problems:
                raise RuntimeError("; ".join(problems))  # triggers rollback

        print("\nLoad committed successfully.")
    except OperationalError as exc:
        sys.exit(f"\nCould not connect/run against Postgres:\n{exc.orig}\n"
                 f"Check that Postgres is running and DATABASE_URL in .env is correct.")
    except (SQLAlchemyError, RuntimeError) as exc:
        sys.exit(f"\nLoad FAILED and was rolled back (database unchanged):\n{exc}")


if __name__ == "__main__":
    main()
