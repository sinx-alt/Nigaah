# Nigaah

Explore NASA FIRMS country-archive satellite detections in Punjab, Uttarakhand and Odisha. The MVP uses SP archive files exclusively for its baselines.

## Run locally

Run these commands from `Nigaah`. Python and Node must be available on your PATH.

1. If dependencies are missing, install the Python requirements and frontend packages in your chosen environment. These installation commands may use the network.

   ```powershell
   python -m pip install -r requirements.txt
   Set-Location frontend
   npm ci
   Set-Location ..
   ```

2. Aggregate completed archives.

   ```powershell
   python scripts\aggregate.py
   ```

3. Start the backend in a separate terminal.

   ```powershell
   python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
   ```

4. Start the frontend in another terminal.

   ```powershell
   Set-Location frontend
   npm run dev
   ```

Open [http://localhost:5173](http://localhost:5173). API documentation is at [http://localhost:8000/docs](http://localhost:8000/docs).

## Refresh

Run `python scripts\aggregate.py` again after more entries appear in `data/processed/archive_status.json` under `finished`. Aggregation takes a snapshot of that list and skips files that cannot be parsed, logging the reason. It never reads the raw directory or in-progress files. The database is published after the build completes. Use **Refresh data** in the app to reload the latest aggregates. If Windows reports that the database is in use, stop the backend, rerun aggregation, then start the backend again.

The aggregate outputs are in `data/aggregates/`. The application reads the SQLite database there. The default-filter CSV exports contain monthly, daily, coverage and 0.05° grid aggregates. The API applies the selected filters to the underlying aggregate observations.

## Methods

- Each sensor is filtered independently. Defaults are type 0, MODIS confidence ≥30 and VIIRS confidence n or h.
- Raw sensor counts are detection counts after those filters. Merged counts are unique 0.01° cell–day pairs across sensors. Merged values are harmonised, provisional / uncalibrated and are available only in months with both sensors.
- Coverage counts days with any archived detections before filtering. A month is marked low when fewer than half its calendar days have detections. This measure cannot establish satellite observation effort. Missing months remain blank.
- Seasonal baselines use the same month in other years, separately for each sensor. Percentiles use linear interpolation. Fewer than five baseline years yields a warning. Percentage deviation is unavailable when the median is zero.
- Detections do not measure burned area. Nearby detections do not prove damage. Overpass timing can miss activity.

The frontend uses React, TypeScript and Vite. The map and range charts use local SVG components because Leaflet and Recharts were unavailable in the offline package cache. The map includes state outlines, grid counts, zoom, pan and a legend. It has no external basemap.

## Verification

```powershell
Set-Location frontend
npm run build
```

The build runs TypeScript checking and Vite. API routes include regions, calendar, anomaly, hotspots, summary and provenance. Data and boundaries must already exist locally. The app does not download data or use the area API.
