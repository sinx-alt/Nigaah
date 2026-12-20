"""Exercise API logic with real loaded months and a test-only baseline subset."""

from unittest.mock import patch
import sqlite3

from fastapi.testclient import TestClient

from backend import main
from backend.data_access import hotspots


def main_test():
    client = TestClient(main.app)
    months = client.get("/api/regions/Punjab/calendar").json()["months"]
    subset = [m for m in months if m["month"] == 11 and 2022 <= m["year"] <= 2025]
    with patch.object(main, "cached_series", return_value=(subset, [])):
        response = client.get("/api/regions/Punjab/anomaly?year=2025&month=11")
    assert response.status_code == 200
    for sensor, entry in response.json()["analysis"].items():
        assert entry["years_used"] == [2022, 2023, 2024]
        assert entry["insufficient_baseline"] and entry["warning"]
        print("Three-year baseline", sensor, entry["years_used"], entry["insufficient_baseline"])
    found = False
    for state in main.STATES:
        rows = client.get(f"/api/regions/{state}/calendar").json()["months"]
        for row in rows:
            for sensor in ("modis", "viirs"):
                if row[sensor] == 0 and row["coverage"][sensor]["days"] == 0:
                    print("Zero archive month", state, row["year"], row["month"], sensor,
                          row[sensor], "days with at least one detection", 0)
                    found = True
                    break
            if found:
                break
        if found:
            break
    assert found, "No actual zero-detection month found"
    old = client.get("/api/regions/Punjab/anomaly?year=2005&month=11").json()
    assert old["analysis"]["merged"]["current"] is None
    assert old["analysis"]["merged"]["median"] is None
    print("2005 merged current/median", old["analysis"]["merged"]["current"],
          old["analysis"]["merged"]["median"])
    # Synthetic, in-memory fixture solely to exercise the 5,001-cell limit.
    with sqlite3.connect(":memory:") as conn:
        conn.execute("CREATE TABLE observations (state, sensor, day, ix, iy, kind, confidence, n)")
        conn.executemany("INSERT INTO observations VALUES (?,?,?,?,?,?,?,?)", (
            ("Synthetic", "modis", "2025-01-01", 7000 + 5 * (i % 100),
             2000 + 5 * (i // 100), "0", "50", 1) for i in range(5001)
        ))
        cells, truncated = hotspots(conn, "Synthetic", "2025-01-01", "2025-01-01", "modis")
        assert len(cells) == 5000 and truncated
        print("Synthetic in-memory cap test", len(cells), "truncated", truncated)
    for path, expected in [
        ("/api/regions/Atlantis/calendar", 404),
        ("/api/regions/Punjab/anomaly?year=1900&month=11", 404),
        ("/api/regions/Punjab/anomaly?year=2025&month=13", 422),
        ("/api/hotspots?state=Punjab&start=2025-12-01&end=2025-11-01", 422),
        ("/api/hotspots?state=Punjab&start=1900-01-01&end=1900-01-02", 404),
        ("/api/regions/Punjab/calendar?type=", 422),
    ]:
        response = client.get(path)
        assert response.status_code == expected, (path, response.status_code)
        print("Bad input", path, response.status_code, response.json()["error"])


if __name__ == "__main__":
    main_test()
