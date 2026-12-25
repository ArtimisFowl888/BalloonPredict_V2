# shab: solar balloon flight prediction

Predicts where solar high-altitude balloons (SHABs) go, how high they float, how warm the envelope and the
air inside get, and where they are likely to land. Version 3 is a ground-up rebuild of
[EarthSHAB](https://github.com/tkschuler/EarthSHAB) V2. The old program is kept unchanged in [`legacy/`](legacy).

![The dashboard with one planned flight and its landing area](docs/dashboard.png)

- **Fast.** One 15 h flight takes about 0.01 s, and 1000 Monte Carlo flights about 1.3 s, on 4 CPU cores. V2 needed 11 s for one flight.
- **Landing areas.** Every balloon gets a 50 % and a 90 % landing area. In a check on 19 real flights, 53 % and 95 % of the landings were inside.
- **Temperatures.** Mean envelope surface, sunlit spot, shaded side, internal air and outside air at every step, ready to compare with a logger.
- **Easy to tune.** Every physical value is one named line. `shab fit` tunes the values you choose to a real flight.
- **Three launch methods.** From the ground, with helium added to the envelope, and towed up by a helium balloon that bursts ("grand slam").

## Install

Needs Python 3.11 or newer.

```bash
git clone https://github.com/ArtimisFowl888/BalloonPredict_V2.git
cd BalloonPredict_V2
pip install -e ".[web]"
```

The first run compiles the flight loop, which takes a few seconds. After that it starts at once.

## Use the dashboard

```bash
shab serve          # then open http://127.0.0.1:8000
```

Press **Example flight**, then **Run**. The tabs are:

| Tab | What it answers |
|---|---|
| Plan | Where will these balloons go, how high, how warm, and where do they land? |
| Compare days | Which of the next days is best for the same launch? |
| Compare values | What changes with a heavier payload, or any other value? |
| Compare with a flight | How close was the prediction to a real track and temperature log? Which values fit better? |

The page works offline once a forecast is on the laptop. Only the street map needs a connection.

## Use the command line

```bash
shab run examples/shab14v/mission.toml                       # predict, with 200 Monte Carlo flights per balloon
shab run mission.toml --out results                          # also write CSV, KML, GeoJSON and a summary
shab run mission.toml --days 5                               # the same launch on five days
shab run mission.toml --sweep payload_mass=0.5,1,1.5,2       # one flight per payload mass
shab run mission.toml --set absorptivity=0.8                 # change any value for one run
shab download mission.toml                                   # fetch the forecast for that place and time
shab compare mission.toml track.csv --sensors temps.csv --column T_internal=TC1
shab fit     mission.toml track.csv --parameters absorptivity,drag_ascent
shab params                                                  # every value that can be changed
```

Copy [`examples/shab14v/mission.toml`](examples/shab14v/mission.toml) to start a mission file. Add one `[[balloon]]` block per
balloon. A misspelled name is an error, so a typo cannot leave a default in place unnoticed.

From Python:

```python
from shab import config, simulate

mission = config.load("examples/shab14v/mission.toml")
result = simulate.run(mission, members=500)
flight = result.nominal["SHAB14-V"].table()      # a pandas table with positions and temperatures
area = result.landing_area("SHAB14-V")           # points, 50 % and 90 % outlines, landing time range
```

## Get a forecast

| Source | Data moved | Notes |
|---|---|---|
| `--source nomads` | about 30 MB, 1 to 3 minutes | Cut to the area around the launch. Holds about the last 10 days. Best in the field. |
| `--source aws` | 1.4 to 2.4 GB | NOAA's archive serves the whole globe only. Has past years. Good for old flights. |
| `--source auto` | either | Tries NOMADS first, then falls back to AWS. Avoid it on a phone link. The dashboard does not offer it. |

Older EarthSHAB GFS files and ERA5 pressure-level files also load as they are.

## Compare with temperatures from a real flight

1. Log time in UTC and name the columns `T_internal_C`, `T_surface_C`, `T_skin_hot_C` or `T_skin_cool_C`, or say which is which with `--column`.
2. **Do not compare one skin sensor with the mean surface temperature.** At float the sunlit spot can be 80 °C warmer than the shaded side.
   Note where the sensor sat and use the sunlit or shaded value.
3. A sensor inside the envelope also feels infrared from the wall. Use a small, shiny, shaded one, away from the film.
4. `compare` answers two questions apart. The free flight shows how good the forecast was. The replay holds the balloon on its real
   track, so only the heat model is tested.

## Where things are

| Path | What |
|---|---|
| `src/shab/physics.py` | One short function per physical relation. Change the physics here. |
| `src/shab/params.py` | Every value with its unit, default and range |
| `src/shab/engine.py` | The compiled flight loop |
| `src/shab/config.py`, `simulate.py` | Mission files, Monte Carlo, landing areas |
| `src/shab/forecast.py`, `download.py` | Weather files |
| `src/shab/flightdata.py`, `compare.py` | Real flights: reading, comparing, tuning |
| `src/shab/web/` | The dashboard |
| `tools/validate.py` | Scores the model against a folder of real flights |
| [`docs/physics.md`](docs/physics.md) | What the model does and where each choice comes from |
| [`docs/validation.md`](docs/validation.md) | How well it matches 37 real flights, and where it does not |

Run the tests with `pip install -e ".[dev]"` and `pytest`.

## Citing

Please cite the work this builds on: T. Schuler,
[Solar Balloons: An Aerial Platform for Planetary Exploration](https://repository.arizona.edu/handle/10150/656740), University of Arizona.

MIT License, see [LICENSE](LICENSE).
