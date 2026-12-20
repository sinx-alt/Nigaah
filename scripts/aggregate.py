"""Aggregate finished country-archive state files. Never reads data/raw."""

import csv
import json
import logging
import math
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from backend.data_access import DB, STATES, filter_sql, series

STATUS = ROOT / "data" / "processed" / "archive_status.json"
INPUT = ROOT / "data" / "processed" / "archive"
OUT = DB.parent
PRODUCTS = {"modis": "modis", "viirs-snpp": "viirs"}
LOG = logging.getLogger("aggregate")

SCHEMA = """
CREATE TABLE files (
    file TEXT PRIMARY KEY, sensor TEXT NOT NULL, year INTEGER NOT NULL,
    rows INTEGER NOT NULL, sha256 TEXT NOT NULL
);
CREATE TABLE observations (
    state TEXT NOT NULL, sensor TEXT NOT NULL, day TEXT NOT NULL,
    ix INTEGER NOT NULL, iy INTEGER NOT NULL, kind TEXT NOT NULL,
    confidence TEXT NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (state,sensor,day,ix,iy,kind,confidence)
) WITHOUT ROWID;
"""
INSERT = """INSERT INTO observations VALUES (?,?,?,?,?,?,?,?)
ON CONFLICT(state,sensor,day,ix,iy,kind,confidence)
DO UPDATE SET n = n + excluded.n"""


def load_file(conn, item):
    product, year = item["product"], int(item["year"])
    if product not in PRODUCTS or not 2000 <= year <= 2100:
        raise ValueError("Unexpected product or year")
    path = INPUT / f"{product}_{year}_states.csv"
    sensor = PRODUCTS[product]
    counts = Counter()
    insert = conn.cursor()
    with path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"latitude", "longitude", "acq_date", "confidence", "type", "state"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError("Missing required columns")
        batch = Counter()
        for line, row in enumerate(reader, 2):
            state, day = row["state"], row["acq_date"]
            if state not in STATES or len(day) != 10 or not day.startswith(f"{year}-"):
                raise ValueError(f"Invalid state or year on line {line}")
            from datetime import date
            date.fromisoformat(day)
            lon, lat = float(row["longitude"]), float(row["latitude"])
            if not math.isfinite(lon) or not math.isfinite(lat):
                raise ValueError(f"Invalid coordinates on line {line}")
            ix, iy = math.floor(lon * 100 + 0.5 + 1e-9), math.floor(lat * 100 + 0.5 + 1e-9)
            kind, confidence = row["type"].strip(), row["confidence"].strip()
            if sensor == "modis" and not confidence.isdigit():
                raise ValueError(f"Invalid MODIS confidence on line {line}")
            if sensor == "viirs" and confidence not in ("l", "n", "h"):
                raise ValueError(f"Invalid VIIRS confidence on line {line}")
            batch[(state, sensor, day, ix, iy, kind, confidence)] += 1
            counts[state] += 1
            if line % 50000 == 0:
                insert.executemany(INSERT, ((*key, n) for key, n in batch.items()))
                batch.clear()
        insert.executemany(INSERT, ((*key, n) for key, n in batch.items()))
    conn.execute("INSERT INTO files VALUES (?,?,?,?,?)",
                 (path.relative_to(ROOT).as_posix(), sensor, year,
                  sum(counts.values()), item.get("sha256", "")))
    return counts


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def exports(conn):
    monthly, daily, coverage = [], [], []
    for state in STATES:
        months, days = series(conn, state)
        for row in months:
            monthly.append({"state": state, **{k: row[k] for k in
                            ("year", "month", "modis", "viirs", "merged")}})
            for sensor, value in row["coverage"].items():
                coverage.append({"state": state, "year": row["year"],
                                 "month": row["month"], "sensor": sensor, **value})
        daily.extend({"state": state, **row} for row in days)
    write_csv(OUT / "monthly.csv", ["state", "year", "month", "modis", "viirs", "merged"], monthly)
    write_csv(OUT / "daily.csv", ["state", "date", "modis", "viirs", "merged"], daily)
    write_csv(OUT / "coverage.csv", ["state", "year", "month", "sensor", "days",
                                    "total_days", "low"], coverage)
    # Default-filter 0.05-degree grids, by state and month.
    grid_path = OUT / "grid.csv"
    with grid_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["state", "month", "latitude", "longitude", "modis", "viirs", "merged"])
        for state in STATES:
            where, params = filter_sql(state, 30, ("n", "h"), ("0",))
            eligible = {(r["year"], r["month"]) for r in series(conn, state)[0]
                        if r["merged"] is not None}
            merged = dict(((month, gx, gy), n) for month, gx, gy, n in conn.execute(
                f"SELECT substr(day,1,7),ix/5,iy/5,COUNT(*) FROM "
                f"(SELECT DISTINCT day,ix,iy FROM observations WHERE {where}) "
                "GROUP BY substr(day,1,7),ix/5,iy/5", params))
            for month, gx, gy, modis, viirs in conn.execute(
                f"SELECT substr(day,1,7),ix/5,iy/5,"
                f"SUM(CASE WHEN sensor='modis' THEN n ELSE 0 END),"
                f"SUM(CASE WHEN sensor='viirs' THEN n ELSE 0 END) "
                f"FROM observations WHERE {where} GROUP BY substr(day,1,7),ix/5,iy/5", params
            ):
                key = (int(month[:4]), int(month[5:7]))
                writer.writerow([state, month, (gy * 5 + 2) / 100, (gx * 5 + 2) / 100,
                                 modis, viirs, merged.get((month, gx, gy)) if key in eligible else None])


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    snapshot = json.loads(STATUS.read_text(encoding="utf-8"))
    finished = snapshot.get("finished", [])
    if not isinstance(finished, list):
        raise SystemExit("Invalid finished list")
    OUT.mkdir(parents=True, exist_ok=True)
    temp = OUT / "observations.build.sqlite"
    if temp.exists():
        raise SystemExit("Build database already exists. Check for another aggregation process.")
    conn = sqlite3.connect(temp)
    totals = Counter({s: 0 for s in STATES})
    try:
        conn.executescript(SCHEMA)
        seen = set()
        for item in finished:
            try:
                ident = (item["product"], int(item["year"]))
                if ident in seen:
                    continue
                with conn:
                    counts = load_file(conn, item)
                seen.add(ident)
                totals.update(counts)
            except (OSError, ValueError, KeyError, TypeError, AttributeError,
                    OverflowError, csv.Error, sqlite3.Error) as exc:
                LOG.warning("Skipping finished entry %s (%s)", item.get("id", "?"), type(exc).__name__)
        if not seen:
            raise SystemExit("No finished CSVs could be loaded")
        conn.execute("CREATE INDEX obs_state_day ON observations(state,day,sensor)")
        conn.commit()
        exports(conn)
        years = list(conn.execute("SELECT sensor,year FROM files ORDER BY sensor,year"))
    finally:
        conn.close()
    for attempt in range(10):
        try:
            temp.replace(DB)
            break
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.5)
    print("Years loaded:", years)
    print("Archive rows per state:", dict(totals))
    print("Aggregates:", OUT)


if __name__ == "__main__":
    main()
