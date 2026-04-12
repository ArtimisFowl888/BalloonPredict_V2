import json
import os
from datetime import datetime

class ConfigManager:
    def __init__(self, config_path="configs/default.json"):
        self.config_path = config_path
        self._config = {}
        self.load_config()

    def load_config(self):
        if not os.path.exists(self.config_path):
            raise FileNotFoundError(f"Config file not found at {self.config_path}")
        with open(self.config_path, 'r') as f:
            self._config = json.load(f)
        self._parse_datetimes()

    def _parse_datetimes(self):
        # Parse datetime strings to datetime objects for simulation compatibility
        if "forecast" in self._config and "forecast_start_time" in self._config["forecast"]:
            self._config["forecast"]["forecast_start_time_iso"] = self._config["forecast"]["forecast_start_time"]
        
        if "simulation" in self._config:
            if "start_time" in self._config["simulation"]:
                # Keep string version if needed, but parse standard one
                self._config["simulation"]["start_time_obj"] = datetime.fromisoformat(self._config["simulation"]["start_time"])
            if "start_coord" in self._config["simulation"] and "timestamp" in self._config["simulation"]["start_coord"]:
                self._config["simulation"]["start_coord"]["timestamp_obj"] = datetime.fromisoformat(self._config["simulation"]["start_coord"]["timestamp"])

        if "netcdf_gfs" in self._config and "forecast" in self._config:
            fc_start = self._config["forecast"]["forecast_start_time"]
            self._config["netcdf_gfs"]["nc_start"] = datetime.fromisoformat(fc_start)
            self._config["netcdf_gfs"]["hourstamp"] = fc_start[11:13]

    def get_config(self):
        return self._config

    def get_api_config(self):
        import copy
        import json
        clean_config = copy.deepcopy(self._config)
        if "simulation" in clean_config:
            clean_config["simulation"].pop("start_time_obj", None)
            if "start_coord" in clean_config["simulation"]:
                clean_config["simulation"]["start_coord"].pop("timestamp_obj", None)
        if "forecast" in clean_config:
            clean_config["forecast"].pop("forecast_start_time_iso", None)
        if "netcdf_gfs" in clean_config:
            clean_config["netcdf_gfs"].pop("nc_start", None)
        return json.loads(json.dumps(clean_config, default=str))

    def update_config(self, new_config_dict):
        # Expects a dict of updates
        def update_dict(d, u):
            for k, v in u.items():
                if isinstance(v, dict):
                    d[k] = update_dict(d.get(k, {}), v)
                else:
                    d[k] = v
            return d
            
        self._config = update_dict(self._config, new_config_dict)
        self.save_config()
        self._parse_datetimes()
        
    def save_config(self):
        # We don't want to save the parsed objects
        save_dict = json.loads(json.dumps(self._config, default=str)) 
        
        # remove internal obj references before saving
        if "forecast" in save_dict:
            save_dict["forecast"].pop("forecast_start_time_iso", None)
        if "simulation" in save_dict:
            save_dict["simulation"].pop("start_time_obj", None)
            if "start_coord" in save_dict["simulation"]:
                save_dict["simulation"]["start_coord"].pop("timestamp_obj", None)
        if "netcdf_gfs" in save_dict:
            save_dict["netcdf_gfs"].pop("nc_start", None)
        
        os.makedirs(os.path.dirname(self.config_path), exist_ok=True)
        with open(self.config_path, 'w') as f:
            json.dump(save_dict, f, indent=2)

# Global accessor for legacy support
config_manager = ConfigManager()
config = config_manager.get_config()

# Backwards compatibility shims
balloon_properties = config['balloon_properties']
forecast = config['forecast']
netcdf_gfs = config['netcdf_gfs']
netcdf_era5 = config['netcdf_era5']
simulation = config['simulation']
earth_properties = config['earth_properties']

# Remap parsed objects back
simulation['start_time'] = simulation.get('start_time_obj', simulation['start_time'])
simulation['start_coord']['timestamp'] = simulation['start_coord'].get('timestamp_obj', simulation['start_coord']['timestamp'])
