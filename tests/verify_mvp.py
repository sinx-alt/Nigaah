"""Independent pandas checks of finished processed CSVs against the local API."""

import calendar
import json
import math
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "data" / "processed" / "archive"
BASE = "http://127.0.0.1:8000"
TARGETS = [("Punjab", 2025, 10), ("Punjab", 2025, 11),
           ("Uttarakhand", 2025, 4), ("Odisha", 2025, 3)]
STATES = {x[0] for x in TARGETS}
RAW = defaultdict(int)
FILTERED = defaultdict(int)
CELLS = defaultdict(set)
READ = []
FILE_ROWS = {}


def fetch(path):
    with urllib.request.urlopen(BASE + path, timeout=120) as response:
        return json.load(response)


def read_data():
    for path in sorted(INPUT.glob("*_states.csv")):
        product, year, _ = path.name.rsplit("_", 2)
        sensor = {"modis": "modis", "viirs-snpp": "viirs"}[product]
        READ.append(path.name)
        FILE_ROWS[path.name] = 0
        for df in pd.read_csv(path, usecols=["state", "acq_date", "latitude", "longitude",
                                            "type", "confidence"],
                              dtype={"state": "string", "acq_date": "string",
                                     "type": "string", "confidence": "string"}, chunksize=100000):
            FILE_ROWS[path.name] += len(df)
            df = df[df.state.isin(STATES)].copy()
            df["year"] = df.acq_date.str[:4].astype(int)
            df["month"] = df.acq_date.str[5:7].astype(int)
            select = ((df.state == "Punjab") & (df.month == 11))
            for state, y, m in TARGETS:
                select |= (df.state == state) & (df.year == y) & (df.month == m)
            df = df[select].copy()
            if df.empty:
                continue
            for (state, y, m), group in df.groupby(["state", "year", "month"]):
                RAW[state, int(y), int(m), sensor] += len(group)
            confidence = df.confidence.str.strip()
            good = df.type.str.strip().eq("0") & (
                pd.to_numeric(confidence, errors="coerce").ge(30) if sensor == "modis"
                else confidence.isin(["n", "h"]))
            df = df[good].copy()
            df["ix"] = np.floor(df.longitude * 100 + 0.5 + 1e-9).astype("int64")
            df["iy"] = np.floor(df.latitude * 100 + 0.5 + 1e-9).astype("int64")
            for (state, y, m), group in df.groupby(["state", "year", "month"]):
                key = (state, int(y), int(m), sensor)
                FILTERED[key] += len(group)
                CELLS[key].update(group[["acq_date", "ix", "iy"]].itertuples(index=False, name=None))


def check_numbers():
    for state, year, month in TARGETS:
        calendar_data = fetch(f"/api/regions/{state}/calendar")
        row = next(r for r in calendar_data["months"] if (r["year"], r["month"]) == (year, month))
        first = f"{year}-{month:02d}-01"
        last = f"{year}-{month:02d}-{calendar.monthrange(year, month)[1]:02d}"
        prefix = (state, year, month)
        result = {"selection": f"{state} {year}-{month:02d}", "sensors": {}}
        for sensor in ("modis", "viirs"):
            key = (*prefix, sensor)
            grid = fetch(f"/api/hotspots?state={state}&start={first}&end={last}&sensor={sensor}")
            unfiltered = fetch(f"/api/regions/{state}/calendar?modis_min=0&viirs=l,n,h&type=all")
            raw_api = next(r for r in unfiltered["months"] if (r["year"], r["month"]) == (year, month))[sensor]
            grid_sum = sum(c["count"] for c in grid["cells"])
            assert not grid["truncated"]
            assert raw_api == RAW[key] and row[sensor] == FILTERED[key]
            assert grid_sum == FILTERED[key]
            result["sensors"][sensor] = {
                "raw_pandas": RAW[key], "raw_api": raw_api,
                "filtered_pandas": FILTERED[key], "calendar_api": row[sensor],
                "unique_cell_days_pandas": len(CELLS[key]), "grid_sum_api": grid_sum,
                "grid_truncated": grid["truncated"],
                "raw_diff": (raw_api or 0) - RAW[key],
                "filtered_diff": (row[sensor] or 0) - FILTERED[key],
                "grid_diff": grid_sum - FILTERED[key],
            }
        merged = len(CELLS[(*prefix, "modis")] | CELLS[(*prefix, "viirs")])
        grid = fetch(f"/api/hotspots?state={state}&start={first}&end={last}&sensor=merged")
        grid_sum = sum(c["count"] for c in grid["cells"])
        modis_only = fetch(f"/api/hotspots?state={state}&start={first}&end={last}&sensor=merged&viirs=")
        modis_sum = sum(c["count"] for c in modis_only["cells"])
        assert not grid["truncated"] and not modis_only["truncated"]
        assert row["merged"] == grid_sum == merged
        assert modis_sum == len(CELLS[(*prefix, "modis")])
        result["merged"] = {"unique_pandas": merged, "calendar_api": row["merged"],
                            "grid_sum_api": grid_sum, "grid_truncated": grid["truncated"],
                            "calendar_diff": (row["merged"] or 0) - merged,
                            "grid_diff": grid_sum - merged,
                            "modis_unique_grid_api": modis_sum,
                            "modis_unique_diff": modis_sum - len(CELLS[(*prefix, "modis")])}
        print(json.dumps(result))


def check_anomaly():
    actual = fetch("/api/regions/Punjab/anomaly?year=2025&month=11")["analysis"]
    for sensor in ("modis", "viirs", "merged"):
        years = range(2000 if sensor == "modis" else 2012, 2025)
        def value(y):
            if sensor == "merged":
                return len(CELLS[("Punjab", y, 11, "modis")] |
                           CELLS[("Punjab", y, 11, "viirs")])
            return FILTERED["Punjab", y, 11, sensor]
        values = pd.Series([value(y) for y in years], dtype="float64")
        current = value(2025)
        median, p10, p90, p95 = (float(values.quantile(p)) for p in (0.5, 0.1, 0.9, 0.95))
        deviation = 100 * (current - median) / median if median else None
        label = ("extreme" if current > p95 else "above" if current > p90 else
                 "below" if current < p10 else "normal")
        expected = dict(current=current, median=median, p10=p10, p90=p90, p95=p95,
                        deviation_percent=deviation, **{"class": label})
        api = {k: actual[sensor][k] for k in expected}
        for key, value in expected.items():
            assert (math.isclose(api[key], value, rel_tol=1e-10, abs_tol=1e-8)
                    if isinstance(value, (int, float)) else api[key] == value), (sensor, key)
        diffs = {k: (api[k] - v if isinstance(v, (int, float)) and api[k] is not None
                     else api[k] != v) for k, v in expected.items()}
        print(json.dumps({"anomaly": sensor, "years": list(years), "values": values.tolist(),
                          "pandas": expected, "api": api, "api_minus_pandas": diffs}))


def check_api():
    provenance = fetch("/api/data/provenance")["files"]
    api_files = {Path(item["file"]).name: item["rows"] for item in provenance}
    assert api_files == FILE_ROWS
    print(json.dumps({"provenance_files_verified": len(api_files),
                      "processed_rows_verified": sum(FILE_ROWS.values())}))
    routes = ["/api/regions", "/api/regions/Punjab/calendar",
              "/api/regions/Punjab/anomaly?year=2025&month=11",
              "/api/hotspots?state=Punjab&start=2000-01-01&end=2025-12-31&sensor=merged",
              "/api/data/provenance", "/api/regions/Punjab/summary?start=2025-11-01&end=2025-11-30"]
    for route in routes:
        data = fetch(route)
        print(json.dumps({"route": route, "status": 200,
                          "metadata": all(k in data for k in ("units", "source", "method")),
                          "cells": len(data["cells"]) if "cells" in data else None,
                          "truncated": data.get("truncated")}))
    bad = ["/api/regions/Atlantis/calendar",
           "/api/regions/Punjab/anomaly?year=1900&month=11",
           "/api/regions/Punjab/anomaly?year=2025&month=13",
           "/api/hotspots?state=Punjab&start=2025-12-01&end=2025-11-01",
           "/api/hotspots?state=Punjab&start=1900-01-01&end=1900-01-02"]
    for route in bad:
        try:
            data = fetch(route)
            print(json.dumps({"bad": route, "status": 200, "error": data.get("error")}))
        except urllib.error.HTTPError as exc:
            print(json.dumps({"bad": route, "status": exc.code,
                              "error": json.load(exc).get("error")}))
    for suffix in ("", "?modis_min=0&viirs=l,n,h&type=all"):
        data = fetch("/api/regions/Punjab/calendar" + suffix)
        row = next(r for r in data["months"] if (r["year"], r["month"]) == (2025, 11))
        print(json.dumps({"filters": suffix or "default", "counts":
                          {s: row[s] for s in ("modis", "viirs", "merged")}}))
    old = fetch("/api/regions/Punjab/anomaly?year=2005&month=11")["analysis"]["merged"]
    print(json.dumps({"merged_2005": old}))


if __name__ == "__main__":
    read_data()
    print(json.dumps({"files_read": READ}))
    check_numbers()
    check_anomaly()
    check_api()
