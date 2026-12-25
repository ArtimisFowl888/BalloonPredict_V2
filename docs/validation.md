# How well it matches real flights

Checked on 25 December 2026 against 37 flights with archived GFS forecasts. "V2" means the original equations (`preset = "earthshab"`) run in the new flight loop.

## Flights used to set the defaults

25 flights: 24 of the 28 flights of 7 m balloons in 2021 (Swaim et al.) and SHAB14-V (6 m, 2022). Three were left out: 4.2 because its payload
count is disputed, and 18.1 and 18.2 because their thicker film was never weighed. 14.2 has no track. Climb rates use ground launches only.

| Average error (model minus real) ± scatter | V3 | V2 |
|---|---|---|
| Overall misfit (1 = as good as expected) | 1.24 | 2.00 |
| Climb rate, 1 to 4 km | −15 ± 17 % | +17 ± 16 % |
| Climb rate, 4 to 10 km | −5 ± 10 % | +19 ± 11 % |
| Climb rate, 10 to 16 km | +8 ± 13 % | +9 ± 14 % |
| Float altitude | +0.6 ± 3.9 % | +3.2 ± 3.9 % |
| Time of sinking below 15 km at sunset | about 2 ± 9 min late | about 23 ± 9 min late |
| Descent rate | 0 ± 8 % | +5 ± 20 % |

The defaults were set before flight 4.2 was found to be in doubt. Fitting again without it improved the misfit only from 1.24 to 1.19, so they were kept.
In an earlier test, values fitted to half of the flight days gave misfits of 1.6 and 1.4 on the other half, still better than V2.

## Flights never used for tuning

Ten 3.5 m balloons, 21 June 2023 (Lien et al.):

| | V3 | V2 |
|---|---|---|
| Float altitude, mean and typical error | 0.0 and 0.5 km | +0.2 and 0.4 km |
| Climb rate, model / real | 0.97 | 1.18 |
| Landing time, mean and typical error (8 balloons) | 18 and 39 min late | 50 and 50 min late |

Float altitude was already good in V2 for these balloons. Climb and landing time are what improved. Two balloons did not come down in the model before the simulation ended.

## Landing

19 flights of 2021 with a tracked descent, using the forecast issued about 13 hours before launch and default settings:

| | V3 | V2 |
|---|---|---|
| Distance between predicted and real landing, median | 115 km | 87 km |
| The same, mean | 101 km | 91 km |

**The single predicted landing point did not get better.** The difference between the two is smaller than the scatter (about 50 km). Forecast wind errors of about 3 m/s,
lasting for hours, add up to about 100 km over a flight, and better balloon physics cannot remove that. Use the landing area, not the point:

| Landing area | Real landings inside |
|---|---|
| 50 % | 53 % |
| 90 % | 95 % |

The wind error and the spread were measured on these same flights, so this shows that the areas are consistent, not that they are proven. New flights are the real test.

## Speed

On 4 CPU cores, for a flight of 15 h: V2 took 11 s for one flight. V3 takes 0.01 s for one, 1.3 s for 1000 and 6.7 s for 5000.

With the original equations, V3 follows the V2 output for SHAB14-V to within 19 m and 0.3 °C until just before the descent.

## What is not confirmed

- **Temperatures.** No measured internal or surface temperature from any flight has been found, so these outputs are untested. See "Known limits" in [physics.md](physics.md).
- **Two flights on 25 August 2022.** With a payload of about 1 kg, a 6 m balloon matches their float altitude (21.0 km, against 20.9 and 21.1) and a 7 m balloon matches their climb better but floats at 22.6 km.
  Their size and mass are from memory, so they were not used.
- **Thicker film (18.1 and 18.2).** With the standard mass the model floats them about 1.3 km too low.
- **Helium added to the envelope.** The amount was not recorded. 1 kg of extra lift was assumed, and the model climbs about 12 % too slowly with it.

## Run it again

```bash
python tools/validate.py FLIGHTS.csv FORECASTS_DIR --cycle 00 --members 200
python tools/validate.py FLIGHTS.csv FORECASTS_DIR --cycle 00 --preset earthshab
```

Do this after changing the physics.
