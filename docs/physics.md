# How the model works

Each relation below is one function in [`src/shab/physics.py`](../src/shab/physics.py). Values in `code` are parameters; see them all with `shab params`.
The equations follow EarthSHAB (Schuler) unless a line says otherwise. Sources are at the end.

## What is solved

Four quantities are stepped forward for each balloon: height, vertical speed, envelope temperature and internal air temperature.
Position follows the forecast wind. The two temperatures are solved together and implicitly, because the film reacts in a few seconds.
That keeps the default 5 s step stable, and a 10 s step gives the same landing time to within a minute.

**Lift** is the weight of the outside air displaced, minus the hot air inside, envelope and payload. The envelope is open at the bottom,
so the inside pressure equals the outside pressure. `volume_factor` is the real volume as a share of a full sphere.

**Envelope heat balance:** sunlight and infrared absorbed, minus infrared emitted, minus heat to the atmosphere, minus heat to the internal air.

**Internal air heat balance:** heat from the envelope, minus the work of expanding while rising, plus outside air drawn in through the mouth while sinking.

**Weather** is read along pressure surfaces, linear in time and space. Outside air temperature and pressure come from the forecast.

## What changed from EarthSHAB, and why

| Change | Reason |
|---|---|
| Internal convection uses dynamic viscosity | The old code used kinematic viscosity in a formula that already has density in it. Heat reached the internal air about 5 times too slowly at 20 km. |
| Outside forced convection uses the formula of Will et al. | The old formula switches at a Reynolds number of 5e4. The published switch is 5e5, so 5e4 looks like a copied typo. It makes the formula negative up to 2.9e5. |
| Free and forced convection are blended | They are about equally strong during ascent, so taking only the larger one leaves heat loss out. |
| Rising air cools as it expands | About 1.35 °C per minute at 2 m/s. The old model left it out, and a high drag factor (4.5) seems to have hidden that. |
| Outside air enters the mouth on descent | The internal air shrinks as it sinks, and an open envelope fills up from below. |
| Sunlight follows its true path near the horizon | With the sun 2° below horizontal at float, 27 % of the direct beam gets through. The old code gave 71 %, so balloons came down more than 20 min too late. |
| No negative reflected sunlight at night | A sign error in the old code. |
| Forecast temperature and pressure | The old code used the standard atmosphere. The 2024 evaluation by Lien et al. recommends this change too. |
| Infrared from the sky thins out with pressure | Measured values at 20 km are 10 to 20 W/m². The old floor was 50. |
| The balloon is warmed before release (`preheat`) | Real balloons leave the hand warm and rise at once. Starting cold delayed the model by 5 to 15 minutes. |

The original equations are still there: use `preset = "earthshab"` in a mission file, or the preset menu in the dashboard.

## Launch methods

- **Ground.** Sun only.
- **Helium added to the envelope.** `helium_lift` is the extra lift in kg at release. The helium mixes with the hot air and leaves through the mouth with it,
  so its lift falls in step with pressure. That matches the flights: faster low down, the same float altitude.
- **Grand slam.** `tow_altitude` and `tow_speed`. A helium balloon tows the empty envelope. When it bursts, the envelope fills with outside air,
  falls, warms up and settles at float. Set `tow_altitude` to the expected burst altitude.

## Surface temperature is three numbers

The film is thin and carries almost no heat sideways, so each spot finds its own balance.

- `T_surface` is the average, which drives the flight.
- `T_skin_hot` is the spot facing the sun.
- `T_skin_cool` is the shaded side.

One skin sensor should be compared with the hot or cool value, depending on where it sat. No published in-flight measurement was found to check these spreads.

## During a flight

`shab.live.predict` starts at the newest reported position. The model is the same, but the track says things that were not known before launch:

- **Which balloon this is.** 1000 candidate balloons that differ by the spreads below are flown from the real take-off. Each one counts by how well it matched
  the real heights so far (400 m, with an hour counting as one observation). At least 100 candidates always keep a say, so that a poor match cannot rest on one lucky flight.
  The prediction uses their weighted mean, and the landing area uses a sample of them.
- **How wrong the forecast wind is here.** The balloon moves with the air, so its drift over the last 10 minutes minus the forecast wind is the forecast's error.
  The error is carried along with the flight and fades with time (`wind_memory_hours`, 8 h) and with height (`wind_memory_depth`, 500 m). As it fades, the random wind error of the landing area takes its place.
- **It turns.** The measured errors rotated clockwise by 14 to 18° per hour. Air that was pushed out of balance circles at the Coriolis rate, 17.7° per hour at 36° N,
  which would explain it. So the carried error turns at that rate too.
- **How warm it is.** The heat model runs along the last hour of the real track to give the starting temperatures.
- **Whether it is still whole.** A balloon that sinks 1.3 times faster than an intact envelope without any lift could is treated as collapsed. It then falls at the speed it was
  measured at, slower as the air gets denser. This is not used in the first 45 minutes after a tow balloon bursts, while the envelope is still filling.

These numbers come from 1511 comparisons of drift and GFS wind along the 2021 flights. At the same height, the error correlates 0.91 with the one 10 minutes later, 0.67 after 2 h and 0.50 after 5 h.
More than about 700 m higher or lower, almost nothing of it is left. This is why the wind far below a floating balloon stays uncertain until it sinks.

## Uncertainty

Monte Carlo flights vary these things (one standard deviation, change them under `[monte_carlo.spread]`):

| What | Spread |
|---|---|
| `volume_factor`, `drag_descent` | 0.10 |
| `absorptivity` | 0.05 |
| `convection_free` | 0.12 |
| `drag_ascent` | 0.20 |
| `ground_albedo` | 0.08 |
| `ground_temperature` | 6 °C |
| `launch_time` | ±5 min, uniform |
| `wind_error` | 1.8 m/s below 8 km, 3.2 m/s above 16 km, for each wind component |

The wind error changes slowly, over about 3.5 h of flight time and 1.5 km of height (`wind_error_hours`, `wind_error_depth`). Independent errors at every step would cancel out
and make landing areas far too small. The sizes were measured by comparing GFS winds with the drift of 27 real balloons.

## Known limits

- **Internal temperature and working volume trade off.** Height data alone cannot tell a warm balloon with a small volume from a cooler one with a large volume.
  At float the default gives about 40 °C inside with 77 % of a sphere. A full sphere would need about 24 °C. **A measured internal temperature settles this.**
- **Envelope optics are unmeasured.** No laboratory value for charcoal-coated film was found. `absorptivity` and `emissivity` are fitted, and thin coatings may differ a lot.
- **Poor darkening.** Lowering `absorptivity` from 0.97 to 0.75 slows the climb by 0.3 m/s and lowers float by 0.7 km. The published pair of a well and a poorly
  darkened balloon differed by about 1 m/s and 2 km, which would need a value near 0.45.
- **Clouds** are one layer that you set by hand (`cloud_fraction`, `cloud_top`). They are not read from the forecast.
- **Wind errors are drawn separately for each balloon.** Balloons launched together would in reality share most of them.
  Live tracking does not pass what one balloon learned about the wind to another either.

## Sources

- Schuler et al. 2020, [solar balloon control](https://asteroids.arizona.edu/TKS_Sol_Bal_AAS_GNC_2020.pdf), and the [EarthSHAB code](https://github.com/tkschuler/EarthSHAB)
- Will et al., [convection from a sphere in air](https://ris.utwente.nl/ws/files/20163165/experimental.pdf)
- [WALRUSS slides, 2025](https://ntrs.nasa.gov/api/citations/20250004297/downloads/2025%20Ballooning%20Presentation%20-%20WALRUSS%20-%206.pdf), for the 5e5 switch
- Norman and Bowman 2014, [free convection and the copied 5e4](https://bovineaerospace.wordpress.com/wp-content/uploads/2014/01/solarb.pdf)
- [JPL Venus aerobot model, 2024](https://arxiv.org/pdf/2411.06643v1), for expansion work
- [NOAA balloon radiation profiles](https://repository.library.noaa.gov/view/noaa/31912/noaa_31912_DS1.pdf), for sky infrared and albedo at 20 km
- Swaim et al. 2024, [28 flights of 7 m balloons](https://arxiv.org/pdf/2406.15365)
- Lien et al. 2024, [evaluation of EarthSHAB on ten 3.5 m balloons](https://doi.org/10.1175/JTECH-D-24-0045.1)
- Bowman et al. 2020, [Heliotrope flights](https://doi.org/10.1175/JTECH-D-19-0175.1), for well and poorly darkened balloons

Some of these were read through a text extractor that drops equations. Check a formula against the PDF before quoting it in a paper.
