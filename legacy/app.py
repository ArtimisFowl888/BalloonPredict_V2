from fastapi import FastAPI, File, UploadFile, Request
from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
import os
import sys
conda_bin = os.path.join(sys.prefix, "Library", "bin")
if os.path.exists(conda_bin):
    os.environ["PATH"] = conda_bin + os.pathsep + os.environ["PATH"]
import io
import pandas as pd
from typing import Optional

import asyncio
from functools import partial
from core.config_manager import config_manager
from core.simulation import run_simulation, run_batch_simulations

app = FastAPI(title="EarthSHAB Dashboard")

# CORS for local dev
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

os.makedirs("static", exist_ok=True)
app.mount("/static", StaticFiles(directory="static"), name="static")

os.makedirs("output", exist_ok=True)
app.mount("/output", StaticFiles(directory="output"), name="output")

@app.get("/")
async def serve_index():
    return FileResponse("static/index.html")

@app.get("/api/config")
async def get_config():
    return JSONResponse(config_manager.get_api_config())

@app.get("/api/progress")
async def get_progress():
    from core import progress
    return JSONResponse(progress.get())

@app.post("/api/config")
async def update_config(request: Request):
    data = await request.json()
    config_manager.update_config(data)
    return JSONResponse({"status": "success", "config": config_manager.get_api_config()})

@app.post("/api/simulate/single")
async def simulate_single(request: Request):
    body = await request.json()
    config_overrides = body.get("config", {})
    loop = asyncio.get_event_loop()
    results = await loop.run_in_executor(None, partial(run_simulation, config_overrides))
    if results:
        return JSONResponse({"status": "success", "data": [results]})
    return JSONResponse({"status": "error", "message": "Simulation failed."}, status_code=500)

@app.post("/api/forecast/download")
async def download_forecast(request: Request):
    from core.forecast_downloader import download_gfs_forecast
    body = await request.json()
    config_overrides = body.get("config", {})
    try:
        loop = asyncio.get_event_loop()
        filename = await loop.run_in_executor(None, partial(download_gfs_forecast, config_overrides))
        return JSONResponse({"status": "success", "file": filename})
    except ValueError as val_e:
         return JSONResponse({"status": "error", "message": str(val_e)}, status_code=500)
    except Exception as e:
         return JSONResponse({"status": "error", "message": str(e)}, status_code=500)

@app.post("/api/simulate/batch")
async def simulate_batch(request: Request):
    body = await request.json()
    config_overrides = body.get("config", {})
    loop = asyncio.get_event_loop()
    results = await loop.run_in_executor(None, partial(run_batch_simulations, config_overrides))
    if results:
        return JSONResponse({"status": "success", "data": results})
    return JSONResponse({"status": "error", "message": "Batch failed."}, status_code=500)

@app.post("/api/simulate/weekly")
async def simulate_weekly(request: Request):
    from core.simulation import run_weekly_outlook
    body = await request.json()
    config_overrides = body.get("config", {})
    loop = asyncio.get_event_loop()
    results = await loop.run_in_executor(None, partial(run_weekly_outlook, config_overrides))
    if len(results) > 0:
        return JSONResponse({"status": "success", "data": results})
    return JSONResponse({"status": "error", "message": "Forecast bounds exceeded immediately."}, status_code=500)

@app.get("/api/history")
async def get_history():
    files = []
    if os.path.exists("output"):
        for f in os.listdir("output"):
            if f.endswith(".csv"):
                stats = os.stat(os.path.join("output", f))
                files.append({
                    "name": f,
                    "url": f"/output/{f}",
                    "size": stats.st_size
                })
    files.sort(key=lambda x: x["name"], reverse=True)
    return JSONResponse({"status": "success", "files": files})

@app.post("/api/upload_historical")
async def upload_historical(file: UploadFile = File(...)):
    """Parse a CSV file structured as APRS coordinates"""
    content = await file.read()
    try:
        # Expecting at least lat, lon, and alt columns
        # Typical APRS columns might include latitude, longitude, altitude, timestamp
        df = pd.read_csv(io.StringIO(content.decode("utf-8")))
        
        # Standardize columns to expected format if possible
        # Assuming typical column formats or just pass through data
        
        # We look for lat, lon, alt lowercase equivalents
        cols = {c.lower(): c for c in df.columns}
        
        lat_col = cols.get('lat', cols.get('latitude', None))
        lon_col = cols.get('lon', cols.get('lng', cols.get('longitude', None)))
        alt_col = cols.get('alt', cols.get('elevation', cols.get('altitude', None)))
        
        if not lat_col or not lon_col:
            return JSONResponse({"status": "error", "message": "CSV missing lat/lon columns"}, status_code=400)
            
        history_points = []
        for i, row in df.iterrows():
            pt = {
                "lat": row[lat_col],
                "lon": row[lon_col]
            }
            if alt_col:
                pt["alt"] = row[alt_col]
            history_points.append(pt)
            
        return JSONResponse({"status": "success", "data": history_points})
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)}, status_code=500)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
