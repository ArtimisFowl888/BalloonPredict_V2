import os
import time
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
import xarray as xr
import pandas as pd
from core.config_manager import config_manager
from core import progress

# ---------------------------------------------------------------------------
# Resilient HTTP helper
# ---------------------------------------------------------------------------
_CONNECT_TIMEOUT = 10   # seconds to establish TCP connection
_READ_TIMEOUT    = 120  # seconds to wait for NOAA to return data
_MAX_RETRIES     = 4    # number of automatic retries
_BACKOFF_FACTOR  = 2    # exponential back-off multiplier (2 → 2s, 4s, 8s, 16s)

def _build_session() -> requests.Session:
    """Return a requests Session with retry logic pre-configured."""
    session = requests.Session()
    retry = Retry(
        total=_MAX_RETRIES,
        backoff_factor=_BACKOFF_FACTOR,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://",  adapter)
    session.headers.update({"User-Agent": "EarthSHAB Simulator/2.0"})
    return session

def _fetch_with_retry(session: requests.Session, url: str, attempt: int = 0):
    """
    GET *url* with timeout + simple outer retry for DNS glitches.
    Returns the Response object on success.
    Raises a human-friendly ValueError on persistent failure.
    """
    try:
        r = session.get(url, timeout=(_CONNECT_TIMEOUT, _READ_TIMEOUT))
        return r
    except requests.exceptions.ConnectionError as exc:
        reason = str(exc)
        if "getaddrinfo failed" in reason or "NameResolutionError" in reason:
            hint = (
                "DNS look-up for nomads.ncep.noaa.gov failed. "
                "Please check your internet connection and try again. "
                "If the problem persists, the NOAA NOMADS server may be temporarily unreachable."
            )
        else:
            hint = f"Network connection error while contacting NOAA: {reason}"
        raise ValueError(hint) from exc
    except requests.exceptions.Timeout:
        raise ValueError(
            f"Request to NOAA timed out after {_READ_TIMEOUT}s. "
            "The server is likely under heavy load — please try again in a few minutes."
        )

def download_gfs_forecast(config_dict=None):
    if config_dict:
        config_manager.update_config(config_dict)
        
    config = config_manager.get_config()
    start_time_str = config["simulation"].get("start_time")
    try:
        dt_start = pd.to_datetime(start_time_str)
    except:
        raise ValueError("Invalid start time format")

    coord = config["simulation"]["start_coord"]
    netcdf_cfg = config["netcdf_gfs"]
    
    lat_range = netcdf_cfg.get("lat_range", 40.0)
    lon_range = netcdf_cfg.get("lon_range", 60.0)
    
    hourstamp = str(netcdf_cfg.get("hourstamp", "12")).zfill(2)
    year = str(dt_start.year)
    month = str(dt_start.month).zfill(2)
    day = str(dt_start.day).zfill(2)
    
    download_days = netcdf_cfg.get("download_days", 1)
    time_slices = int(download_days * 8)
    
    # Coordinates to bound the request payload from NOAA
    lat_i = coord["lat"]
    lon_i = coord["lon"] % 360 # Convert to NOMADS longitude
    
    top_lat = min(90, lat_i + lat_range)
    bottom_lat = max(-90, lat_i - lat_range)
    right_lon = min(360, lon_i + lon_range)
    left_lon = max(0, lon_i - lon_range)
    
    os.makedirs('forecasts', exist_ok=True)
    out_filename = f"forecasts/gfs_0p25_{year}{month}{day}_{hourstamp}_web.nc"
    
    datasets = []
    temp_files = []
    
    try:
        session = _build_session()
        progress.start("Downloading GRIB Forecast", time_slices, f"Connecting to NOAA servers...")
        for i in range(time_slices):
            fcst_hr = i * 3
            progress.update(i, f"Fetching f{fcst_hr:03d}z block ({i+1} of {time_slices})")
            # Use HTTP Filter Service instead of retired DODS
            url = f"https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl?file=gfs.t{hourstamp}z.pgrb2.0p25.f{fcst_hr:03d}&all_lev=on&var_HGT=on&var_TMP=on&var_UGRD=on&var_VGRD=on&subregion=&leftlon={left_lon}&rightlon={right_lon}&toplat={top_lat}&bottomlat={bottom_lat}&dir=%2Fgfs.{year}{month}{day}%2F{hourstamp}%2Fatmos"
            
            r = _fetch_with_retry(session, url)
            
            if r.status_code == 404:
                # NOAA may not have processed this far ahead, stop loop
                break
            elif r.status_code != 200:
                raise ValueError(f"HTTP Return Code {r.status_code} while downloading block f{fcst_hr:03d}z. NOAA has likely not yet computed the latest {hourstamp}z GFS cycle for {year}-{month}-{day}, or it is purged. Request an earlier date or wait a few hours!")
            
            tmp_grb = f"forecasts/tmp_{fcst_hr}.grb2"
            with open(tmp_grb, "wb") as f:
                f.write(r.content)
            temp_files.append(tmp_grb)
            
            # Load with cfgrib targeting pressure surfaces
            try:
                ds = xr.open_dataset(tmp_grb, engine="cfgrib", backend_kwargs={'filter_by_keys': {'typeOfLevel': 'isobaricInhPa'}})
                # Convert valid_time (time + step) into the primary 'time' dimension
                # This ensures compatibility with legacy GFS.py which expects a 1D time array.
                vtime = ds.valid_time.values
                ds = ds.drop_vars(['time', 'step', 'valid_time'], errors='ignore')
                ds = ds.expand_dims(time=[vtime])
                datasets.append(ds)
            except Exception as e:
                # Some slices might be corrupt or missing isobaric layers, skip safely
                continue
                
            # Be kind to NOAA servers
            time.sleep(0.5)
            
        if not datasets:
            progress.finish()
            raise ValueError("No forecast layers retrieved. Ensure your target date is close to the present.")
            
        # Combine across time dimension
        progress.update(time_slices, "Stitching time slices into NetCDF...")
        combined = xr.concat(datasets, dim="time")
        
        # Rename dimensions and variables...
        rename_map = {
            'isobaricInhPa': 'lev',
            'latitude': 'lat',
            'longitude': 'lon',
            'gh': 'hgtprs',
            't': 'tmpprs',
            'u': 'ugrdprs',
            'v': 'vgrdprs'
        }
        
        # Filter rename map to only including existing variables
        actual_rename = {k: v for k, v in rename_map.items() if k in combined.dims or k in combined.data_vars}
        renamed_dataset = combined.rename(actual_rename)
        
        # Ensure time is at the beginning of the dimension list for legacy lookups
        # Some netcdf readers are sensitive to dim order
        if 'time' in renamed_dataset.dims:
             renamed_dataset = renamed_dataset.transpose('time', ...)
             
        # Export as monolithic NetCDF
        if os.path.exists(out_filename):
            os.remove(out_filename)
        renamed_dataset.to_netcdf(out_filename)
        
        # Free memory and cleanup
        combined.close()
        renamed_dataset.close()
        for ds in datasets:
            ds.close()
        
        progress.finish()
            
    finally:
        # Erase temporary binary GRIB artifacts regardless of success/fail
        import glob
        for tmp_grb in temp_files:
            if os.path.exists(tmp_grb):
                try:
                    os.remove(tmp_grb)
                except:
                    pass
            for idx_file in glob.glob(tmp_grb + "*.idx"):
                try: os.remove(idx_file)
                except: pass
            
    # Inject active filename into current configs so system uses it blindly
    mapped_time = f"{year}-{month}-{day} {hourstamp}:00:00"
    config_manager.update_config({
        "forecast": {
            "forecast_start_time": mapped_time
        },
        "netcdf_gfs": {
            "nc_file": out_filename
        }
    })
    
    return out_filename
