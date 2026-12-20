"""Nigaah read-only API over the latest published aggregates."""

import json
from contextlib import closing
from datetime import date
from functools import lru_cache
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from shapely.geometry import mapping, shape

from .data_access import (
    DB, STATES, available_months, connect, file_info, hotspots, metadata, series, summary,
)

ROOT = Path(__file__).resolve().parents[1]
app = FastAPI(title="Nigaah", version="0.1.0")
app.add_middleware(CORSMiddleware, allow_origins=["http://localhost:5173"],
                   allow_methods=["GET"], allow_headers=["*"])


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code,
                        content={**metadata(), "error": exc.detail})


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={
        **metadata(), "error": "Invalid request parameters",
        "fields": [list(error["loc"]) for error in exc.errors()],
    })


def region(state):
    if state not in STATES:
        raise HTTPException(404, "Unknown state")
    return state


def filters(modis_min: int = Query(30, ge=0, le=100),
            viirs: str = "n,h", kind: str = Query("0", alias="type")):
    levels = tuple(dict.fromkeys(x.strip() for x in viirs.split(",") if x.strip()))
    if not set(levels).issubset({"l", "n", "h"}):
        raise HTTPException(422, "VIIRS confidence must use l, n or h")
    kinds = None if kind == "all" else tuple(x.strip() for x in kind.split(",") if x.strip())
    if kinds is not None and (not kinds or not set(kinds).issubset({"0", "1", "2", "3"})):
        raise HTTPException(422, "Type must use 0, 1, 2, 3 or all")
    return modis_min, levels, kinds


def filter_meta(f):
    return {"modis_min": f[0], "viirs": list(f[1]),
            "type": "all" if f[2] is None else list(f[2])}


def version():
    try:
        return DB.stat().st_mtime_ns
    except FileNotFoundError:
        raise HTTPException(503, "Run scripts/aggregate.py first") from None


def ensure_period(start, end, sensor=None):
    version()
    with closing(connect()) as conn:
        months = available_months(conn, start, end)
    if sensor == "merged":
        valid = any({"modis", "viirs"}.issubset(s) for s in months.values())
    elif sensor:
        valid = any(sensor in s for s in months.values())
    else:
        valid = bool(months)
    if not valid:
        raise HTTPException(404, "No loaded archive data for this period and sensor")


@lru_cache(maxsize=48)
def cached_series(stamp, state, f):
    with closing(connect()) as conn:
        return series(conn, state, *f)


@lru_cache(maxsize=3)
def boundary(state):
    data = json.loads((ROOT / "data" / "boundaries" / f"{state}.geojson").read_text(encoding="utf-8"))
    return {"type": "FeatureCollection", "features": [
        {**feature, "geometry": mapping(shape(feature["geometry"]).simplify(0.01, preserve_topology=True))}
        for feature in data["features"]
    ]}


@app.get("/api/regions")
def regions():
    return {**metadata(), "boundary_source": "geoBoundaries India ADM1",
            "regions": [{"name": s, "boundary": boundary(s)} for s in STATES]}


@app.get("/api/regions/{state}/calendar")
def calendar_data(state: str, f=Depends(filters)):
    months, _ = cached_series(version(), region(state), f)
    return {**metadata(filter_meta(f)), "state": state, "months": months}


def percentile(values, p):
    position = (len(values) - 1) * p
    lo = int(position)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (position - lo)


@app.get("/api/regions/{state}/anomaly")
def anomaly(state: str, year: int = Query(..., ge=1900, le=2100),
            month: int = Query(..., ge=1, le=12), f=Depends(filters)):
    region(state)
    import calendar
    ensure_period(date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1]))
    months, _ = cached_series(version(), region(state), f)
    target = next((r for r in months if r["year"] == year and r["month"] == month), None)
    result = {}
    for sensor in ("modis", "viirs", "merged"):
        baseline = sorted((r[sensor], r["year"]) for r in months
                          if r["month"] == month and r["year"] != year and r[sensor] is not None)
        current = target[sensor] if target else None
        years = sorted(y for _, y in baseline)
        values = [v for v, _ in baseline]
        entry = {"current": current, "years_used": years, "insufficient_baseline": len(values) < 5,
                 "coverage": target["coverage"][sensor] if target else None,
                 "median": None, "p10": None, "p90": None, "p95": None,
                 "deviation_percent": None, "class": None, "warning": None}
        if current is None:
            entry["warning"] = "No comparable archive data for this sensor in the selected month."
            entry["why"] = entry["warning"]
            result[sensor] = entry
            continue
        if len(values) < 5:
            entry["warning"] = "Fewer than five other years have data for this month."
            entry["why"] = "There are too few baseline years to classify this month."
        else:
            median, p10, p90, p95 = (percentile(values, p) for p in (0.5, 0.1, 0.9, 0.95))
            entry.update(median=median, p10=p10, p90=p90, p95=p95)
            label = ("extreme" if current > p95 else "above" if current > p90
                     else "below" if current < p10 else "normal")
            entry.update({"class": label, "deviation_percent":
                          (100 * (current - median) / median) if median else None})
            entry["why"] = (f"This month has {current} "
                            f"{'cell-days' if sensor == 'merged' else 'detections'}, "
                            f"compared with a median of {median:g} across {len(values)} other years.")
        result[sensor] = entry
    return {**metadata(filter_meta(f)), "state": state, "year": year,
            "month": month, "analysis": result}


@app.get("/api/hotspots")
def hotspot_data(state: str, start: date, end: date,
                 sensor: str = Query("merged", pattern="^(modis|viirs|merged)$"),
                 f=Depends(filters)):
    region(state)
    if start > end:
        raise HTTPException(422, "Start must be on or before end")
    ensure_period(start, end, sensor)
    with closing(connect()) as conn:
        cells, truncated = hotspots(conn, state, start.isoformat(), end.isoformat(), sensor, *f)
    return {**metadata(filter_meta(f)), "state": state, "start": start, "end": end,
            "sensor": sensor, "grid_degrees": 0.05, "cells": cells, "truncated": truncated}


@app.get("/api/regions/{state}/summary")
def region_summary(state: str, start: date, end: date, f=Depends(filters)):
    region(state)
    if start > end:
        raise HTTPException(422, "Start must be on or before end")
    ensure_period(start, end)
    with closing(connect()) as conn:
        counts = summary(conn, state, start.isoformat(), end.isoformat(), *f)
    return {**metadata(filter_meta(f)), "state": state, "start": start, "end": end,
            "total_days": (end - start).days + 1, **counts}


@app.get("/api/data/provenance")
def provenance():
    version()
    with closing(connect()) as conn:
        files = file_info(conn)
    return {**metadata({"modis_min": 30, "viirs": ["n", "h"], "type": ["0"]}),
            "years": sorted({f["year"] for f in files}), "files": files,
            "limitations": ["Counts are detections, not burned area.",
                            "Nearby detections do not prove damage.",
                            "Overpass timing can miss activity.",
                            "Merged values are provisional and uncalibrated."]}
