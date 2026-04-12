# Changelog

All notable changes to EarthSHAB are documented here.

---

## [2.0.0] — 2026-04-11

### Added
- **FastAPI web application** (`app.py`) replacing the CLI-only workflow
  - Interactive browser dashboard for editing all simulation parameters live
  - REST API endpoints for single, batch, and 7-day weekly outlook simulations
  - Historical APRS CSV upload and flight overlay on interactive map
- **`core/` package** — web-app-specific orchestration layer
  - `config_manager.py` — JSON-backed runtime configuration manager
  - `simulation.py` — unified simulation runner (single, batch, weekly)
  - `forecast_downloader.py` — NOAA GFS HTTP Filter Service downloader
    (replaces the retired OpenDAP/DODS system)
- **`configs/default.json`** — centralized default configuration for the web app
- **`static/`** — single-page frontend (HTML + vanilla JS + CSS)
  - Interactive Leaflet map with trajectory plotting
  - Real-time parameter editing panel
- **ERA5 support** fully integrated into web app via `ERA5.py`
- **Batch simulation sweep** — vary payload mass over a configurable bracket
- **7-day weekly outlook** — automated batch runs for consecutive forecast days
- **`forecast_processing/`** — GFS ↔ ERA5 format conversion utilities

### Changed
- GFS NetCDF download migrated from retired NOAA OpenDAP/DODS to the
  **NOAA Grib Filter HTTP Service** (`nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl`)
- `GFS.py` updated to read time units directly from NetCDF metadata
  (fixes `OverflowError` with newer `cftime` / `netCDF4` versions)
- `requirements.txt` updated: added `fastapi`, `uvicorn`, `python-multipart`,
  `cfgrib`, `xarray`, `requests`; removed `cfgrib` from commented-out status

### Deprecated
- Legacy CLI entry points (`main.py`, `predict.py`, `trapezoid.py`, `saveNETCDF.py`,
  `windmap.py`) are retained for reference but superseded by the web app

---

## [1.2.0]

- New `saveNETCDF.py` script with discontinuation of NOAA's OpenDAP Server
  - Also works with AWS GFS Script (slightly different results due to formatting/conversion)
- Now supports Python 3.11 and many newer dependencies
- Added some initial forecast processing test cases between GFS sources
- Added edge case handling for GFS boundary lookups to match ERA5 behavior
- Note: GFS download from NOAA vs AWS has slight differences

## [1.1.0]

- Added ERA5 reanalysis functionality
- Added Documentation in readthedocs format
- Updated the NetCDF lookup scheme in GFS to be significantly faster
- Added checks to see if simulation will go out of bounds or over time
- Configuration file reorganization and update

## [1.0.1]

- Added `predict.py` and rainbow trajectory prediction for multiple float altitudes

## [1.0.0]

- The original EarthSHAB software
