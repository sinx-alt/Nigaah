"""Fetch FIRMS area CSVs and clip copies to Indian state boundaries.

Run from any directory. Paths are relative to the project root.
For --archive, set FIRMS_INDIA_ARCHIVE_URL_TEMPLATE in .env to a verified
HTTPS India-yearly CSV URL template with {source} and {year} placeholders.
Archive mode only accepts complete calendar years within the requested and
available ranges. The first response is checked before any archive is saved.
"""

import argparse
import csv
import hashlib
import io
import json
import logging
import re
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import geopandas as gpd
import requests
from dotenv import dotenv_values
from shapely.geometry import Point

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
RAW = DATA / "raw"
BOUNDARIES = DATA / "boundaries"
PROCESSED = DATA / "processed"
MANIFEST = DATA / "manifest.csv"
FIELDS = ["file", "source", "sensor", "processing", "date_range", "rows",
          "download_time", "sha256"]
RANGES = {
    "MODIS_SP": ("2000-11-01", "2026-10-31"),
    "VIIRS_SNPP_SP": ("2012-01-20", "2026-09-30"),
    "VIIRS_NOAA20_SP": ("2018-04-01", "2026-09-30"),
    "VIIRS_NOAA20_NRT": ("2026-10-01", "2026-12-19"),
    "VIIRS_NOAA21_NRT": ("2024-01-17", "2026-12-20"),
}
STATES = ("Punjab", "Uttarakhand", "Odisha")
GROUPS = {
    "MODIS": ("MODIS_SP",),
    "VIIRS_SNPP": ("VIIRS_SNPP_SP",),
    "VIIRS_NOAA20": ("VIIRS_NOAA20_SP", "VIIRS_NOAA20_NRT"),
    "VIIRS_NOAA21": ("VIIRS_NOAA21_NRT",),
}
LOG = logging.getLogger("firms")


class FirmsError(RuntimeError):
    """An error message safe to display without exposing request URLs."""


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--test", action="store_true",
                        help="Use Punjab, 2025-10-15 through 2025-11-15")
    parser.add_argument("--states", nargs="+", choices=STATES)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--sources", nargs="+", choices=tuple(RANGES) + tuple(GROUPS))
    parser.add_argument("--archive", action="store_true",
                        help="Use configured India yearly CSV template")
    args = parser.parse_args()
    if args.test and any((args.states, args.start, args.end)):
        parser.error("--test cannot be combined with --states, --start or --end")
    if args.test:
        args.states = ["Punjab"]
        args.start, args.end = date(2025, 10, 15), date(2025, 11, 15)
    if not args.start or not args.end or args.start > args.end:
        parser.error("Supply an ordered --start and --end, or use --test")
    args.states = list(dict.fromkeys(args.states or STATES))
    sources = args.sources or list(GROUPS)
    args.sources = list(dict.fromkeys(
        source for item in sources for source in GROUPS.get(item, (item,))
    ))
    return args


class Client:
    """Pace all requests and avoid logging URLs or exception messages."""

    def __init__(self):
        self.session = requests.Session()
        self.last = 0.0

    def get(self, url, stream=False):
        for attempt in range(5):
            time.sleep(max(0, 1.1 - (time.monotonic() - self.last)))
            self.last = time.monotonic()
            try:
                response = self.session.get(url, timeout=(20, 180), stream=stream)
            except requests.RequestException:
                if attempt == 4:
                    raise RuntimeError("Network request failed") from None
            else:
                if response.status_code not in (429, 500, 502, 503, 504):
                    return response
                if attempt == 4:
                    return response
                retry_after = response.headers.get("Retry-After", "")
                response.close()
                if retry_after.isdigit():
                    time.sleep(min(int(retry_after), 600))
            time.sleep(min(2 ** attempt, 30))
        raise RuntimeError("Request failed")


def checked(response):
    if response.status_code != 200:
        status = response.status_code
        response.close()
        raise FirmsError(f"HTTP {status}")
    return response


def availability(client, key):
    url = f"https://firms.modaps.eosdis.nasa.gov/api/data_availability/csv/{key}/ALL"
    with checked(client.get(url)) as response:
        records = list(csv.DictReader(io.StringIO(response.text)))
    available = {}
    for row in records:
        name = row.get("data_id", "")
        start, end = row.get("min_date", ""), row.get("max_date", "")
        # Log only identifiers and dates with the expected format.
        if re.fullmatch(r"[A-Z0-9_]+", name):
            dates = (date.fromisoformat(start), date.fromisoformat(end))
            LOG.info("Availability %s %s through %s", name, *dates)
            if name in RANGES:
                available[name] = dates
    if not available:
        raise RuntimeError("No recognized availability records")
    return available


def boundaries(client, states):
    BOUNDARIES.mkdir(parents=True, exist_ok=True)
    paths = {s: BOUNDARIES / f"{s}.geojson" for s in states}
    missing = [s for s, path in paths.items() if not path.exists()]
    if missing:
        meta_url = "https://www.geoboundaries.org/api/current/gbOpen/IND/ADM1/"
        with checked(client.get(meta_url)) as response:
            download_url = response.json()["gjDownloadURL"]
        if not download_url.startswith("https://"):
            raise RuntimeError("Boundary download requires HTTPS")
        with checked(client.get(download_url)) as response:
            collection = response.json()
        aliases = {"odisha": "odisha", "orissa": "odisha",
                   "uttarakhand": "uttarakhand", "uttaranchal": "uttarakhand",
                   "punjab": "punjab"}
        for state in missing:
            features = [
                feature for feature in collection["features"]
                if aliases.get(feature["properties"]["shapeName"].strip().lower())
                == state.lower()
            ]
            if not features:
                raise RuntimeError(f"Boundary unavailable for {state}")
            paths[state].write_text(json.dumps({
                "type": "FeatureCollection", "features": features
            }), encoding="utf-8")
    result = {}
    for state, path in paths.items():
        frame = gpd.read_file(path)
        if frame.empty or frame.crs is None:
            raise RuntimeError(f"Invalid boundary for {state}")
        result[state] = frame.to_crs("EPSG:4326").geometry.union_all()
    return result


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def manifest_read():
    if not MANIFEST.exists():
        return {}
    with MANIFEST.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames != FIELDS:
            raise RuntimeError("Unexpected manifest columns")
        return {row["file"]: row for row in reader}


def manifest_write(records):
    tmp = MANIFEST.with_suffix(".csv.part")
    with tmp.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(records.values())
    tmp.replace(MANIFEST)


def count_rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        if not {"latitude", "longitude"}.issubset(header):
            raise RuntimeError("Response is not a FIRMS CSV")
        return sum(1 for row in reader if row)


def save_response(response, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_suffix(".csv.part")
    try:
        with checked(response), part.open("wb") as handle:
            for block in response.iter_content(1024 * 1024):
                if block:
                    handle.write(block)
        count_rows(part)
        part.replace(path)
    finally:
        if part.exists():
            part.unlink()


def download(client, url, path):
    for attempt in range(3):
        try:
            save_response(client.get(url, stream=True), path)
            return
        except requests.RequestException:
            if attempt == 2:
                raise FirmsError("Download interrupted") from None
            time.sleep(2 ** attempt)


def clip(path, state, polygon):
    dest = PROCESSED / state / path.relative_to(RAW)
    if dest.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(".csv.part")
    try:
        with path.open(encoding="utf-8-sig", newline="") as src, \
                part.open("w", encoding="utf-8", newline="") as out:
            reader = csv.DictReader(src)
            writer = csv.DictWriter(out, fieldnames=reader.fieldnames)
            writer.writeheader()
            for row in reader:
                try:
                    point = Point(float(row["longitude"]), float(row["latitude"]))
                except (KeyError, ValueError, TypeError):
                    raise RuntimeError("Invalid fire coordinates") from None
                if polygon.covers(point):
                    writer.writerow(row)
        part.replace(dest)
    finally:
        if part.exists():
            part.unlink()


def record_file(path, source, start, end, records):
    name = path.relative_to(ROOT).as_posix()
    records[name] = {
        "file": name, "source": source, "sensor": source.rsplit("_", 1)[0],
        "processing": source.rsplit("_", 1)[1],
        "date_range": f"{start}..{end}", "rows": count_rows(path),
        "download_time": datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(),
        "sha256": digest(path),
    }
    manifest_write(records)


def already_saved(path, records):
    name = path.relative_to(ROOT).as_posix()
    if not path.exists():
        return False
    if name in records and digest(path) != records[name]["sha256"]:
        raise RuntimeError("Existing file checksum mismatch")
    return True


def chunks(start, end):
    while start <= end:
        last = min(start + timedelta(days=4), end,
                   date(start.year, 12, 31))
        yield start, last
        start = last + timedelta(days=1)


def intervals(args, available):
    for source in args.sources:
        if source not in available:
            LOG.warning("Source unavailable: %s", source)
            continue
        low, high = map(date.fromisoformat, RANGES[source])
        live_low, live_high = available[source]
        start = max(args.start, low, live_low)
        end = min(args.end, high, live_high)
        if start > end:
            LOG.info("No valid dates for %s in requested interval", source)
            continue
        LOG.info("Using %s %s through %s (%s)", source, start, end,
                 source.rsplit("_", 1)[1])
        yield source, start, end


def fetch_area(client, key, jobs, polygons, records):
    for source, start, end in jobs:
        for state, polygon in polygons.items():
            bbox = ",".join(str(n) for n in polygon.bounds)
            for first, last in chunks(start, end):
                path = RAW / source / str(first.year) / f"{state}_{first}_{last}.csv"
                try:
                    if not already_saved(path, records):
                        days = (last - first).days + 1
                        url = (f"https://firms.modaps.eosdis.nasa.gov/api/area/csv/"
                               f"{key}/{source}/{bbox}/{days}/{first}")
                        download(client, url, path)
                    record_file(path, source, first, last, records)
                    clip(path, state, polygon)
                except Exception as exc:
                    detail = str(exc) if isinstance(exc, FirmsError) else type(exc).__name__
                    LOG.error("Failed %s %s %s (%s)", source, state, first, detail)


def fetch_archive(client, template, jobs, polygons, records):
    if not template or not template.startswith("https://"):
        raise FirmsError("Set FIRMS_INDIA_ARCHIVE_URL_TEMPLATE to a verified HTTPS template")
    first_request = True
    for source, start, end in jobs:
        for year in range(start.year, end.year + 1):
            first, last = date(year, 1, 1), date(year, 12, 31)
            if first < start or last > end:
                LOG.info("Skipping incomplete archive year %s %s", source, year)
                continue
            path = RAW / source / str(year) / f"India_{year}.csv"
            try:
                if not already_saved(path, records):
                    url = template.format(source=source, year=year)
                    response = client.get(url, stream=True)
                    if first_request and response.status_code != 200:
                        status = response.status_code
                        response.close()
                        raise SystemExit(f"Archive test failed: HTTP {status}")
                    first_request = False
                    save_response(response, path)
                record_file(path, source, first, last, records)
                for state, polygon in polygons.items():
                    clip(path, state, polygon)
            except Exception as exc:
                LOG.error("Archive failed %s %s (%s)", source, year, type(exc).__name__)
                if first_request:
                    raise RuntimeError("Archive test failed") from None


def main():
    args = parse_args()
    DATA.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(DATA / "fetch_firms.log", encoding="utf-8")])
    settings = dotenv_values(ROOT / ".env")
    key = (settings.get("FIRMS_MAP_KEY") or "").strip()
    if not key:
        raise SystemExit("FIRMS_MAP_KEY missing or empty")
    client = Client()
    try:
        available = availability(client, key)
        jobs = list(intervals(args, available))
        if not jobs:
            LOG.info("No eligible requests")
            return
        polygons = boundaries(client, args.states)
        records = manifest_read()
        if args.archive:
            fetch_archive(client, settings.get("FIRMS_INDIA_ARCHIVE_URL_TEMPLATE"),
                          jobs, polygons, records)
        else:
            fetch_area(client, key, jobs, polygons, records)
    except FirmsError as exc:
        LOG.error("Run stopped: %s", exc)
        raise SystemExit(1) from None
    except Exception as exc:
        LOG.error("Run stopped (%s)", type(exc).__name__)
        raise SystemExit(1) from None
    finally:
        client.session.close()


if __name__ == "__main__":
    main()
