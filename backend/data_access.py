"""Queries over country-archive aggregates. No raw-data access."""

import calendar
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "aggregates" / "observations.sqlite"
STATES = ("Punjab", "Uttarakhand", "Odisha")
SENSORS = ("modis", "viirs")
SOURCE = "NASA FIRMS country archive, SP"
METHOD = (
    "Detections are filtered per sensor. Harmonised, provisional / uncalibrated "
    "merged counts are unique 0.01-degree cells per day. The day count means "
    "days with at least one detection before filtering, not observation effort."
)
SENSOR_START = {"modis": date(2000, 11, 1), "viirs": date(2012, 1, 20)}


def metadata(filters=None):
    return {"units": "detections; merged in cell-days", "source": SOURCE,
            "method": METHOD, "filters": filters or {}}


def connect():
    return sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)


def available_months(conn, start=None, end=None):
    """Months covered by loaded annual files, accounting for sensor start dates."""
    result = defaultdict(set)
    for sensor, year in conn.execute("SELECT DISTINCT sensor, year FROM files"):
        for month in range(1, 13):
            first = max(date(year, month, 1), SENSOR_START[sensor])
            last = date(year, month, calendar.monthrange(year, month)[1])
            if first <= last and (start is None or last >= start) and (end is None or first <= end):
                result[(year, month)].add(sensor)
    return result


def filter_sql(state, modis_min, viirs_levels, kinds, start=None, end=None):
    clauses = ["state = ?"]
    params = [state]
    sensors = ["(sensor = 'modis' AND CAST(confidence AS INTEGER) >= ?)"]
    params.append(modis_min)
    if viirs_levels:
        sensors.append("(sensor = 'viirs' AND confidence IN (" +
                       ",".join("?" for _ in viirs_levels) + "))")
        params.extend(viirs_levels)
    clauses.append("(" + " OR ".join(sensors) + ")")
    if kinds is not None:
        if not kinds:
            clauses.append("0")
        else:
            clauses.append("kind IN (" + ",".join("?" for _ in kinds) + ")")
            params.extend(str(k) for k in kinds)
    if start:
        clauses.append("day >= ?")
        params.append(str(start))
    if end:
        clauses.append("day <= ?")
        params.append(str(end))
    return " AND ".join(clauses), params


def series(conn, state, modis_min=30, viirs_levels=("n", "h"), kinds=("0",)):
    """A loaded file with no matching detections has zero counts."""
    available = available_months(conn)
    coverage = defaultdict(set)
    for day, sensor in conn.execute(
        "SELECT DISTINCT day, sensor FROM observations WHERE state = ?", (state,)
    ):
        coverage[sensor].add(day)
    where, params = filter_sql(state, modis_min, viirs_levels, kinds)
    counts = {(day, sensor): n for day, sensor, n in conn.execute(
        f"SELECT day, sensor, SUM(n) FROM observations WHERE {where} GROUP BY day, sensor",
        params,
    )}
    merged = dict(conn.execute(
        f"SELECT day, COUNT(*) FROM (SELECT DISTINCT day, ix, iy FROM observations "
        f"WHERE {where}) GROUP BY day", params
    ))
    days = sorted(set().union(*coverage.values())) if coverage else []
    daily = []
    months = {}
    for (year, month), sensors in sorted(available.items()):
        total = calendar.monthrange(year, month)[1]
        prefix = f"{year:04d}-{month:02d}"
        sensor_days = {s: {d for d in coverage[s] if d.startswith(prefix)} for s in SENSORS}
        merged_days = (sensor_days["modis"] | sensor_days["viirs"]
                       if set(SENSORS).issubset(sensors) else set())
        day_sets = {**sensor_days, "merged": merged_days}
        months[(year, month)] = {
            "year": year, "month": month,
            "modis": 0 if "modis" in sensors else None,
            "viirs": 0 if "viirs" in sensors else None,
            "merged": 0 if set(SENSORS).issubset(sensors) else None,
            "coverage": {s: {"days": len(day_sets[s]), "total_days": total,
                              "low": len(day_sets[s]) / total < 0.5}
                         for s in (*SENSORS, "merged")},
        }
    for day in days:
        year, month = int(day[:4]), int(day[5:7])
        record = {"date": day, "modis": None, "viirs": None, "merged": None}
        for sensor in SENSORS:
            if day in coverage[sensor]:
                record[sensor] = counts.get((day, sensor), 0)
        daily.append(record)
        key = (year, month)
        if key not in months:
            continue
        for sensor in SENSORS:
            value = record[sensor]
            if value is not None and months[key][sensor] is not None:
                months[key][sensor] += value
        if months[key]["merged"] is not None:
            months[key]["merged"] += merged.get(day, 0)
    for record in daily:
        day = record["date"]
        month = months.get((int(day[:4]), int(day[5:7])))
        if month and month["merged"] is not None:
            record["merged"] = merged.get(day, 0)
    return list(months.values()), daily


def hotspots(conn, state, start, end, sensor, modis_min=30,
             viirs_levels=("n", "h"), kinds=("0",)):
    where, params = filter_sql(state, modis_min, viirs_levels, kinds, start, end)
    if sensor in SENSORS:
        where += " AND sensor = ?"
        params.append(sensor)
        inner = f"SELECT ix, iy, n FROM observations WHERE {where}"
        query = (f"SELECT ix / 5 AS gx, iy / 5 AS gy, SUM(n) AS total "
                 f"FROM ({inner}) GROUP BY gx, gy ORDER BY total DESC LIMIT 5001")
    else:
        # A merged series requires both loaded sensor files for the year.
        where += (" AND substr(day,1,4) IN (SELECT CAST(year AS TEXT) FROM files "
                  "GROUP BY year HAVING COUNT(DISTINCT sensor) = 2)")
        query = (f"SELECT ix / 5 AS gx, iy / 5 AS gy, COUNT(*) AS total FROM "
                 f"(SELECT DISTINCT day, ix, iy FROM observations WHERE {where}) "
                 "GROUP BY gx, gy ORDER BY total DESC LIMIT 5001")
    rows = conn.execute(query, params).fetchall()
    return [{"latitude": (gy * 5 + 2) / 100, "longitude": (gx * 5 + 2) / 100,
             "count": n} for gx, gy, n in rows[:5000]], len(rows) > 5000


def summary(conn, state, start, end, modis_min=30, viirs_levels=("n", "h"), kinds=("0",)):
    available = available_months(conn, date.fromisoformat(start), date.fromisoformat(end))
    sensors = set().union(*available.values()) if available else set()
    raw_days = dict(conn.execute(
        "SELECT sensor, COUNT(DISTINCT day) FROM observations "
        "WHERE state = ? AND day BETWEEN ? AND ? GROUP BY sensor", (state, start, end)))
    where, params = filter_sql(state, modis_min, viirs_levels, kinds, start, end)
    counts = dict(conn.execute(
        f"SELECT sensor,SUM(n) FROM observations WHERE {where} GROUP BY sensor", params))
    eligible = [f"{y:04d}-{m:02d}" for (y, m), values in available.items()
                if set(SENSORS).issubset(values)]
    merged = None
    if eligible:
        merged = conn.execute(
            f"SELECT COUNT(*) FROM (SELECT DISTINCT day,ix,iy FROM observations WHERE {where} "
            "AND substr(day,1,7) IN (" + ",".join("?" for _ in eligible) + "))",
            params + eligible).fetchone()[0]
    return {s: counts.get(s, 0) if s in sensors else None for s in SENSORS} | {
        "merged": merged, "coverage_days": {s: raw_days.get(s, 0) for s in SENSORS}}


def file_info(conn):
    return [dict(zip(("file", "sensor", "year", "rows"), row))
            for row in conn.execute("SELECT file, sensor, year, rows FROM files ORDER BY year, sensor")]
