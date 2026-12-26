import math
import pandas as pd
import numpy as np
import os
import fluids
from core.config_manager import config_manager
from core import progress
import solve_states
import GFS
import ERA5
import radiation

def run_simulation(config_dict=None, id_prefix="sim"):
    """
    Runs a single trajectory simulation.
    Returns a dictionary of trajectory data.
    """
    if config_dict:
        config_manager.update_config(config_dict)
    
    config = config_manager.get_config()
    
    GMT = 0 # Output relative to UTC for consistency in web app
    sim_cfg = config['simulation']
    fc_cfg = config['forecast']
    
    coord = sim_cfg['start_coord'].copy()
    t = sim_cfg['start_time_obj'] if 'start_time_obj' in sim_cfg else pd.to_datetime(sim_cfg['start_time'])
    coord['timestamp'] = t
    
    try:
        if fc_cfg['forecast_type'] == "ERA5":
            gfs = ERA5.ERA5(coord)
        else:
            gfs = GFS.GFS(coord)
    except ValueError as e:
        print(f"Simulation Init Error: {e}")
        return None

    min_alt = sim_cfg['min_alt']
    alt_sp = sim_cfg['alt_sp']
    v_sp = sim_cfg['v_sp']
    dt = sim_cfg['dt']
    atm = fluids.atmosphere.ATMOSPHERE_1976(min_alt)
    GFSrate = fc_cfg['GFSrate']

    # Tracking Variables
    T_s = [atm.T]
    T_i = [atm.T]
    T_atm = [atm.T]
    el = [min_alt]
    v = [0.]
    coords = [coord]
    lat = [coord["lat"]]
    lon = [coord["lon"]]
    
    timestamps = [t.isoformat()]
    
    simulation_time = int(sim_cfg["sim_time"] * 3600 * (1 / dt))

    e = solve_states.SolveStates()
    descent = False

    for i in range(0, simulation_time):
        T_s_new, T_i_new, T_atm_new, el_new, v_new, q_rad, q_surf, q_int = e.solveVerticalTrajectory(
            t, T_s[i], T_i[i], el[i], v[i], coords[i], alt_sp, v_sp
        )

        if v_new < -3.0 and el_new > 15000:
            descent = True

        if descent:
            v_new = -3
            el_new = el[i] + v_new * dt
            if el_new < min_alt:
                el_new = min_alt
                v_new = 0

        T_s.append(T_s_new)
        T_i.append(T_i_new)
        el.append(el_new)
        v.append(v_new)
        T_atm.append(T_atm_new)
        
        t = t + pd.Timedelta(seconds=dt)
        timestamps.append(t.isoformat())

        if i % GFSrate == 0:
            try:
                lat_new, lon_new, x_wind_vel, y_wind_vel, x_wind_vel_old, y_wind_vel_old, bearing, nearest_lat, nearest_lon, nearest_alt = gfs.getNewCoord(coords[i], dt * GFSrate)
            except ValueError as val_e:
                print(f"Simulation Bounds Ended: {val_e}")
                break

        coord_new = {
            "lat": lat_new,
            "lon": lon_new,
            "alt": el_new,
            "timestamp": t,
        }

        coords.append(coord_new)
        lat.append(lat_new)
        lon.append(lon_new)

    mass = config["balloon_properties"]["mp"]
    results = {
        "mass": mass,
        "timestamps": timestamps,
        "altitudes": el,
        "latitudes": lat,
        "longitudes": lon,
        "T_i": T_i,
        "T_atm": T_atm,
        "T_s": T_s
    }
    
    # Save to CSV
    os.makedirs("output", exist_ok=True)
    filename = f"output/{id_prefix}_mass_{mass}kg_{timestamps[0].replace(':', '-')}.csv"
    try:
        df = pd.DataFrame({
            "timestamp": timestamps,
            "lat": lat,
            "lon": lon,
            "altitude": el,
            "T_i_K": T_i,
            "T_atm_K": T_atm
        })
        df.to_csv(filename, index=False)
    except Exception as io_e:
        print(f"Failed to save CSV: {io_e}")
    
    return results

def run_batch_simulations(config_dict=None, id_prefix="batch"):
    """
    Runs multiple simulations by varying the payload mass (similar to predict_week.py)
    Returns a list of result dictionaries.
    """
    if config_dict:
        config_manager.update_config(config_dict)
    
    config = config_manager.get_config()
    baseline_mass = config["balloon_properties"]["mp"]
    
    sim_cfg = config.get("simulation", {})
    count = sim_cfg.get("bracket_count", 5)
    step = sim_cfg.get("bracket_step", 0.5)
    
    half_floor = count // 2
    start_mass = baseline_mass - (half_floor * step)
    
    masses = []
    for i in range(count):
        masses.append(start_mass + (i * step))
        
    # ensure baseline is in there
    if baseline_mass not in masses:
        masses.append(baseline_mass)
    masses.sort()
    
    all_results = []
    
    start_time_str = sim_cfg.get("start_time", "")
    # Format nicely if it's a full ISO string: "2026-04-11 14:01:00" → keep as-is
    try:
        import pandas as pd
        start_time_str = pd.to_datetime(start_time_str).strftime("%Y-%m-%d %H:%Mz")
    except:
        pass
    
    progress.start("Running Simulations", len(masses), f"Preparing {len(masses)} mass bracket runs...")
    for idx, mass in enumerate(masses):
        if mass <= 0:
            continue
        progress.update(idx, f"Mass {mass:.2f} kg  ({idx+1}/{len(masses)})  ·  Launch: {start_time_str}")
        # Temporarily update config for mass
        config_manager.update_config({"balloon_properties": {"mp": mass}})
        res = run_simulation(id_prefix=f"{id_prefix}_{mass}kg")
        if res:
            all_results.append(res)
        
    # Reset mass
    config_manager.update_config({"balloon_properties": {"mp": baseline_mass}})
    progress.finish()
    
    return all_results

def run_weekly_outlook(config_dict=None):
    """
    Runs `run_batch_simulations` for 7 consecutive days starting from the requested time.
    """
    if config_dict:
        config_manager.update_config(config_dict)
        
    config = config_manager.get_config()
    original_start_string = config["simulation"].get("start_time")
    original_t = pd.to_datetime(original_start_string)
    
    weekly_results = []
    failed_days = 0
    
    progress.start("Weekly Outlook", 7, "Starting 7-day forecast run...")
    for day_offset in range(7):
        target_t = original_t + pd.Timedelta(days=day_offset)
        
        print(f"Calculating Day {day_offset + 1}/7 Outlook: {target_t}")
        progress.update(day_offset, f"Day {day_offset+1} of 7  ·  Launch: {target_t.strftime('%Y-%m-%d %H:%Mz')}")
        # Update simulation start time temporarily
        config_manager.update_config({
            "simulation": {
                "start_time": target_t.isoformat()
            }
        })
        
        day_results = run_batch_simulations(id_prefix=f"outlook_day{day_offset+1}")
        if len(day_results) > 0:
            weekly_results.append({
                "day": day_offset + 1,
                "start_time": target_t.isoformat(),
                "simulations": day_results
            })
        else:
            print(f"Unable to compute Day {day_offset + 1} (Forecast Bounds Exceeded).")
            failed_days += 1
            break # If one day fails due to bounds, subsequent days will also fail
            
    # Revert config to original
    config_manager.update_config({
        "simulation": {
            "start_time": original_start_string
        }
    })
    
    progress.finish()
    return weekly_results
