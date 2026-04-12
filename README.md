[![Python 3.11](https://img.shields.io/badge/python-3.11-blue.svg)](https://www.python.org/downloads/release/python-3110/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688?logo=fastapi)](https://fastapi.tiangolo.com/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

# EarthSHAB V2 — Solar Balloon Trajectory Prediction Dashboard

EarthSHAB V2 is an interactive web application for predicting the 3D flight trajectories of **solar high-altitude balloons (SHABs)** on Earth. It is a full modernization of the original [EarthSHAB](https://github.com/tkschuler/EarthSHAB) CLI toolset, rebuilt as a FastAPI-powered backend with a dynamic single-page frontend.

The goal of this project is to speed up simulation run time and set up along with a web GUI to make the process easier and faster to get information for operational flight campaign planning.

Solar balloons generate lift entirely from absorbed solar radiation — no helium, no onboard fuel. EarthSHAB models the thermal dynamics and couples them with NOAA GFS wind forecasts to predict complete 3D trajectories.

---

## ✨ Features

| Feature | Description |
|---|---|
| **Single Simulation** | Run a trajectory for one balloon configuration |
| **Batch Simulation** | Sweep over a range of payload masses to estimate trajectory dispersion |
| **7-Day Weekly Outlook** | Automatically compute batch forecasts for the next 7 days |
| **Live Forecast Download** | Pull the latest GFS 0.25° forecast directly from NOAA's HTTP Filter Service |
| **Historical Flight Overlay** | Upload an APRS.fi CSV to compare predicted vs. actual trajectories on the map |
| **Interactive Dashboard** | Edit all simulation parameters in-browser; results plotted on an interactive map |

---

## 🗂 Project Structure

```
EarthSHAB_V2/
├── app.py                    # FastAPI application entry point
├── GFS.py                    # GFS NetCDF reader & wind interpolation engine
├── ERA5.py                   # ERA5 reanalysis reader (alternative forecast source)
├── radiation.py              # Solar/thermal radiation model
├── solve_states.py           # ODE solver for vertical balloon dynamics
├── sphere_balloon.py         # Balloon geometry & thermodynamics
├── trapezoid.py              # Trapezoid integration for descent
├── predict.py                # Legacy CLI: multi-altitude trajectory rainbow
├── main.py                   # Legacy CLI: single-trajectory runner
├── saveNETCDF.py             # Legacy CLI: manual GFS NetCDF downloader
├── windmap.py                # Legacy CLI: wind-layer visualization
├── config_earth.py           # Legacy CLI: configuration file
│
├── core/                     # Web-app-specific modules
│   ├── config_manager.py     # Centralized runtime config (JSON-backed)
│   ├── simulation.py         # Simulation orchestration (single, batch, weekly)
│   └── forecast_downloader.py# NOAA GFS HTTP Filter Service downloader
│
├── configs/
│   └── default.json          # Default simulation configuration
│
├── static/                   # Frontend assets
│   ├── index.html
│   ├── main.js
│   └── styles.css
│
├── balloon_data/
│   └── SHAB14V-APRS.csv      # Example real APRS flight data (SHAB14-V)
│
├── forecast_processing/      # Utilities for converting between GFS/ERA5 formats
├── tests/                    # Comparison & debug test scripts
├── docs/                     # Sphinx documentation source
│
├── forecasts/                # ⚠️ Runtime: GFS NetCDF files downloaded here (gitignored)
├── output/                   # ⚠️ Runtime: Simulation CSVs saved here (gitignored)
└── trajectories/             # ⚠️ Runtime: Generated HTML trajectory maps (gitignored)
```

---

## 🛠 Installation

### 1. Clone the repository

```bash
git clone https://github.com/ArtimisFowl888/BalloonPredict_V2.git
cd EarthSHAB
```

### 2. Create a conda environment (recommended)

`cfgrib` and `eccodes` (required for GRIB2 decoding) are most reliably installed through conda:

```bash
conda create -n earthshab python=3.11 pip
conda activate earthshab
conda install -c conda-forge cfgrib eccodes
```

### 3. Install Python dependencies

```bash
pip install -r requirements.txt
pip install -e .
```

> **Note:** If you skip the conda install of `cfgrib`, the **Download Forecast** feature will not work. All other features (simulating from a pre-downloaded `.nc` file) will still function.

---

## 🚀 Running the Web App

```bash
python app.py
```

Then open your browser to **http://127.0.0.1:8000**

Alternatively with uvicorn directly (for development with auto-reload):

```bash
uvicorn app:app --reload --host 127.0.0.1 --port 8000
```

---

## ⚙️ Configuration

All parameters are stored in `configs/default.json` and can be edited live in the browser dashboard. Key parameters:

### Balloon Properties
| Parameter | Description | Default |
|---|---|---|
| `d` | Envelope diameter (m) | 6 |
| `mp` | Payload mass (kg) | 0.7 |
| `absEnv` | Envelope absorptivity | 0.98 |
| `emissEnv` | Envelope emissivity | 0.95 |

### Simulation
| Parameter | Description | Default |
|---|---|---|
| `start_time` | Launch datetime (ISO 8601 UTC) | — |
| `start_coord` | Launch lat/lon/alt | — |
| `sim_time` | Simulation duration (hours) | 15 |
| `alt_sp` | Float altitude setpoint (m) | 15,000 |
| `dt` | timestep (seconds) | 1 |

### Forecast (GFS)
| Parameter | Description | Default |
|---|---|---|
| `nc_file` | Path to local NetCDF forecast | `forecasts/...` |
| `forecast_start_time` | When the GFS run starts | matches `hourstamp` |
| `hourstamp` | GFS cycle hour (`00`, `06`, `12`, `18`) | `12` |
| `download_days` | Days of forecast to download (1–7) | 1 |
| `lat_range` / `lon_range` | Geographic bounding box (degrees) | 40° / 60° |

---

## 📡 API Reference

The FastAPI backend exposes the following endpoints (docs at `/docs`):

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/` | Serves the web dashboard |
| `GET` | `/api/config` | Fetch current simulation config |
| `POST` | `/api/config` | Update simulation config |
| `POST` | `/api/simulate/single` | Run a single trajectory simulation |
| `POST` | `/api/simulate/batch` | Run batch simulations (mass sweep) |
| `POST` | `/api/simulate/weekly` | Run 7-day weekly outlook |
| `POST` | `/api/forecast/download` | Download latest GFS forecast from NOAA |
| `GET` | `/api/history` | List saved output CSV files |
| `POST` | `/api/upload_historical` | Upload an APRS CSV for flight overlay |

---

## ⚠️ Known Caveats

- **GFS forecast availability**: NOAA only keeps GFS forecasts online for approximately **10 days**. To simulate a historical date you must have previously downloaded and saved the corresponding `.nc` file.
- **`cfgrib` on Windows**: Installation via pip alone is often unreliable on Windows. Use the conda method above.
- **ERA5 reanalysis**: ERA5 support requires a separately downloaded NetCDF file from the [Copernicus Climate Data Store](https://cds.climate.copernicus.eu/). Set `forecast_type` to `"ERA5"` in the config and point `netcdf_era5.filename` to your file.
- **First run**: You must have a valid forecast `.nc` file in `forecasts/` before running a simulation. Use the **Download Forecast** button in the dashboard, or run the legacy `saveNETCDF.py` script.

---

## 📚 Legacy CLI Scripts

The following scripts from EarthSHAB v1.x are still present for reference and still function with `config_earth.py`:

| Script | Purpose |
|---|---|
| `main.py` | Single trajectory runner with Plotly output |
| `predict.py` | Multi-altitude trajectory rainbow |
| `trapezoid.py` | Descent-phase specialized simulation |
| `saveNETCDF.py` | Download GFS NetCDF manually |
| `windmap.py` | Wind-layer visualization |

---

## 🌍 Citing EarthSHAB

If EarthSHAB played an important role in your research, please cite the following publication where EarthSHAB was first introduced:

> [Solar Balloons — An Aerial Platform for Planetary Exploration](https://repository.arizona.edu/handle/10150/656740)
> University of Arizona, tkschuler

---

## 📄 License

MIT License — see [LICENSE](LICENSE) for details.
