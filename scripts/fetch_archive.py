"""Download and process FIRMS India country archives in priority order.

The raw country CSVs remain unchanged. State assignment uses the same
geoBoundaries loader as fetch_firms.py. No area-API data is used.
"""

import csv
import hashlib
import json
import logging
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from itertools import islice

import requests
from shapely.geometry import Point
from shapely.prepared import prep

from fetch_firms import (
    BOUNDARIES, DATA, FIELDS, MANIFEST, RAW, ROOT, STATES,
    Client, boundaries, digest, manifest_read,
)

ARCHIVE = RAW / "archive"
OUTPUT = DATA / "processed" / "archive"
STATUS = DATA / "processed" / "archive_status.json"
PRODUCTS = {"modis": "MODIS_SP", "viirs-snpp": "VIIRS_SNPP_SP"}
OUTPUT_FIELDS = [
    "latitude", "longitude", "acq_date", "acq_time", "satellite",
    "confidence", "frp", "daynight", "type", "product", "state",
]
LOG = logging.getLogger("archive")


class ArchiveError(RuntimeError):
    """A message safe to show without exposing request URLs."""


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def jobs():
    for year in range(2025, 1999, -1):
        yield "modis", year
        if year >= 2012:
            yield "viirs-snpp", year


def raw_path(product, year):
    return ARCHIVE / f"{product}_{year}_India.csv"


def relative(path):
    return path.relative_to(ROOT).as_posix()


class Bookkeeping:
    """Serialize manifest and status writes across the three workers."""

    def __init__(self):
        self.lock = threading.Lock()
        self.records = manifest_read()
        self.active = {}
        self.finished = {}
        self.failed = {}
        self.previous = {}
        if STATUS.exists():
            try:
                old = json.loads(STATUS.read_text(encoding="utf-8"))
                self.previous = {
                    item["id"]: item for item in old.get("finished", [])
                }
            except (ValueError, KeyError, TypeError):
                LOG.warning("Previous status could not be read")

    def status_locked(self):
        STATUS.parent.mkdir(parents=True, exist_ok=True)
        totals = Counter({state: 0 for state in STATES})
        for item in self.finished.values():
            totals.update(item["rows_per_state"])
        snapshot = {
            "updated_at": utc_now(),
            "finished": list(self.finished.values()),
            "in_progress": list(self.active.values()),
            "rows_per_state": dict(totals),
            "mb_per_s": round(sum(x["mb_per_s"] for x in self.active.values()), 3),
            "failed": list(self.failed.values()),
        }
        part = STATUS.with_suffix(".json.part")
        part.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
        part.replace(STATUS)

    def start(self, ident, product, year):
        with self.lock:
            self.active[ident] = {
                "id": ident, "product": product, "year": year,
                "stage": "checking", "mb_done": 0, "mb_per_s": 0,
            }
            self.status_locked()

    def progress(self, ident, done, speed, stage="downloading", eta=None):
        with self.lock:
            self.active[ident].update(
                stage=stage, mb_done=round(done, 3), mb_per_s=round(speed, 3),
                eta_seconds=round(max(0, eta)) if eta is not None else None
            )
            self.status_locked()
            LOG.info("%s %.1f MB, %.2f MB/s, ETA %s", ident, done, speed,
                     f"{max(0, eta):.0f}s" if eta is not None else "unknown")

    def entry(self, path):
        with self.lock:
            return self.records.get(relative(path))

    def record(self, path, product, year, rows, checksum):
        source = PRODUCTS[product]
        item = {
            "file": relative(path), "source": source,
            "sensor": source.rsplit("_", 1)[0], "processing": "SP",
            "date_range": f"{year}-01-01..{year}-12-31", "rows": rows,
            "download_time": utc_now(), "sha256": checksum,
        }
        with self.lock:
            self.records[item["file"]] = item
            MANIFEST.parent.mkdir(parents=True, exist_ok=True)
            part = MANIFEST.with_suffix(".csv.part")
            with part.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=FIELDS)
                writer.writeheader()
                writer.writerows(self.records.values())
            part.replace(MANIFEST)

    def finish(self, ident, product, year, checksum, counts, speed):
        with self.lock:
            self.active.pop(ident, None)
            self.finished[ident] = {
                "id": ident, "product": product, "year": year,
                "sha256": checksum, "rows_per_state": dict(counts),
                "mb_per_s": round(speed, 3),
            }
            self.status_locked()
            LOG.info("%s finished: %s", ident, dict(counts))

    def fail(self, ident, detail):
        with self.lock:
            self.active.pop(ident, None)
            self.failed[ident] = {"id": ident, "error": detail}
            self.status_locked()
            LOG.error("%s failed: %s", ident, detail)


def fetch_file(product, year, path, book, ident):
    """Download to a temporary file and publish only a complete response."""
    url = (f"https://firms.modaps.eosdis.nasa.gov/data/country/"
           f"{product}/{year}/{product}_{year}_India.csv")
    part = path.with_suffix(".csv.part")
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(5):
        try:
            with requests.get(url, stream=True, timeout=(30, 240),
                              headers={"Accept-Encoding": "identity"}) as response:
                status = response.status_code
                if status in (429, 500, 502, 503, 504):
                    raise ArchiveError(f"HTTP {status}")
                if status != 200:
                    raise ArchiveError(f"HTTP {status}")
                expected = response.headers.get("Content-Length", "")
                expected = int(expected) if expected.isdigit() else None
                h = hashlib.sha256()
                done = 0
                started = last_report = time.monotonic()
                with part.open("wb") as f:
                    for block in response.iter_content(1024 * 1024):
                        if not block:
                            continue
                        f.write(block)
                        h.update(block)
                        done += len(block)
                        now = time.monotonic()
                        if now - last_report >= 2:
                            speed = done / 1_000_000 / max(now - started, 0.001)
                            eta = ((expected - done) / (speed * 1_000_000)
                                   if expected and speed else None)
                            book.progress(ident, done / 1_000_000, speed, eta=eta)
                            last_report = now
                if expected is not None and done != expected:
                    raise requests.ConnectionError("Incomplete response")
                speed = done / 1_000_000 / max(time.monotonic() - started, 0.001)
                book.progress(ident, done / 1_000_000, speed, "validating")
            # Reject HTML and other non-CSV responses before publishing.
            with part.open(encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                if not set(OUTPUT_FIELDS[:-2]).issubset(reader.fieldnames or []):
                    raise ArchiveError("Missing required CSV columns")
                rows = sum(1 for _ in reader)
            part.replace(path)
            book.record(path, product, year, rows, h.hexdigest())
            return h.hexdigest(), speed
        except (requests.RequestException, ArchiveError) as exc:
            retryable = (isinstance(exc, requests.RequestException)
                         or str(exc) in {"HTTP 429", "HTTP 500", "HTTP 502",
                                        "HTTP 503", "HTTP 504"})
            if part.exists():
                part.unlink()
            if not retryable or attempt == 4:
                detail = str(exc) if isinstance(exc, ArchiveError) else type(exc).__name__
                raise ArchiveError(detail) from None
            LOG.warning("%s retry %s", ident, attempt + 1)
            time.sleep(min(2 ** attempt, 30))
        finally:
            if part.exists():
                part.unlink()
    raise ArchiveError("Download failed")


def process_file(path, product, year, polygons):
    """Stream CSV chunks and retain points covered by a state polygon."""
    boxes = {state: polygons[state].bounds for state in STATES}
    prepared = {state: prep(polygons[state]) for state in STATES}
    counts = Counter({state: 0 for state in STATES})
    OUTPUT.mkdir(parents=True, exist_ok=True)
    dest = OUTPUT / f"{product}_{year}_states.csv"
    part = dest.with_suffix(".csv.part")
    try:
        with path.open(encoding="utf-8-sig", newline="") as src, \
                part.open("w", encoding="utf-8", newline="") as out:
            reader = csv.DictReader(src)
            if not set(OUTPUT_FIELDS[:-2]).issubset(reader.fieldnames or []):
                raise ArchiveError("Missing required CSV columns")
            writer = csv.DictWriter(out, fieldnames=OUTPUT_FIELDS)
            writer.writeheader()
            while True:
                batch = list(islice(reader, 50_000))
                if not batch:
                    break
                for row in batch:
                    try:
                        lon, lat = float(row["longitude"]), float(row["latitude"])
                    except (ValueError, TypeError):
                        raise ArchiveError("Invalid coordinates") from None
                    for state in STATES:
                        west, south, east, north = boxes[state]
                        if west <= lon <= east and south <= lat <= north:
                            if prepared[state].covers(Point(lon, lat)):
                                output = {field: row[field] for field in OUTPUT_FIELDS[:-2]}
                                output.update(product=product, state=state)
                                writer.writerow(output)
                                counts[state] += 1
                                break
        part.replace(dest)
    finally:
        if part.exists():
            part.unlink()
    return counts


def run_job(product, year, polygons, book):
    ident = f"{product}_{year}"
    path = raw_path(product, year)
    try:
        book.start(ident, product, year)
        entry = book.entry(path)
        if path.exists():
            if not entry or not entry.get("sha256"):
                raise ArchiveError("Existing raw file has no manifest checksum")
            checksum = digest(path)
            if checksum != entry["sha256"]:
                raise ArchiveError("Existing raw checksum mismatch")
            if entry["source"] != PRODUCTS[product] or entry["processing"] != "SP":
                raise ArchiveError("Manifest source mismatch")
            speed = 0.0
            LOG.info("%s verified existing raw file", ident)
        else:
            if entry:
                raise ArchiveError("Manifest entry exists but raw file is missing")
            checksum, speed = fetch_file(product, year, path, book, ident)
        previous = book.previous.get(ident, {})
        output = OUTPUT / f"{product}_{year}_states.csv"
        if (previous.get("sha256") == checksum and output.exists()
                and "rows_per_state" in previous):
            counts = Counter(previous["rows_per_state"])
            LOG.info("%s reusing processed file", ident)
        else:
            book.progress(ident, path.stat().st_size / 1_000_000, speed, "processing")
            counts = process_file(path, product, year, polygons)
        book.finish(ident, product, year, checksum, counts, speed)
    except Exception as exc:
        detail = str(exc) if isinstance(exc, ArchiveError) else type(exc).__name__
        book.fail(ident, detail)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    book = Bookkeeping()
    client = Client()
    try:
        polygons = boundaries(client, STATES)
    except Exception as exc:
        LOG.error("Boundary setup failed (%s)", type(exc).__name__)
        raise SystemExit(1) from None
    finally:
        client.session.close()
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(run_job, product, year, polygons, book)
                   for product, year in jobs()]
        for future in as_completed(futures):
            future.result()
    LOG.info("Finished %s files, %s failures", len(book.finished), len(book.failed))


if __name__ == "__main__":
    main()
