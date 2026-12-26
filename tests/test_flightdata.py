"""Reading real logs, with the faults real logs have."""

import io

import numpy as np
import pytest

from shab.flightdata import FlightDataError, SensorLog, Track, flown_part, read_sensors, read_track, takeoff_time
from shab.forecast import to_epoch

T0 = to_epoch("2024-06-21T14:00Z")


def log(header, *rows):
    return io.StringIO("\n".join([header, *(",".join(map(str, r)) for r in rows)]) + "\n")


def track(alt, step=60.0, start=0.0):
    alt = np.asarray(alt, float)
    t = start + step * np.arange(len(alt))
    return Track(t, np.full(len(t), 35.0), -106 + t / 1e5, alt, SensorLog())


# ----------------------------------------------------------------------- reading


def test_aprs_export_as_it_comes(example):
    t = read_track(example / "track.csv")
    assert t.time[0] == to_epoch("2022-08-22T14:37:53Z")
    assert (t.lat[0], t.lon[0], t.alt[0]) == (34.64267, -106.83283, 1556.92)
    assert (np.diff(t.time) > 0).all() and 18_000 < t.alt.max() < 23_000
    assert t.sensors.readings == {}


def test_commas_and_quotes_in_aprs_comments():
    text = 'time,lasttime,lat,lng,speed,course,altitude,comment\n' + "".join(
        f'2024-06-21 14:0{i}:00,2024-06-21 14:0{i}:00,35.0,-106.{i},4,262,{1500 + 10 * i}," StrTrk, 88 ""9"" "\n' for i in range(4))
    t = read_track(io.StringIO(text))
    assert t.time[0] == T0 and t.alt.tolist() == [1500, 1510, 1520, 1530]


@pytest.mark.parametrize("stamps", [
    ["2024-06-21 14:00:00", "2024-06-21 14:01:00"], ["2024-06-21T14:00:00Z", "2024-06-21T14:01:00Z"],
    ["2024-06-21T08:00:00-06:00", "2024-06-21T08:01:00-06:00"], [int(T0), int(T0) + 60], [T0 + 0.0, T0 + 60.0],
    ["2024-06-21 14:00:00.000", "2024-06-21 14:01"], ["06/21/2024 14:00", "06/21/2024 14:01"],
])
def test_ways_to_write_time(stamps):
    t = read_track(log("Timestamp,Latitude,Longitude,Altitude_m", (stamps[0], 35, -106, 1500), (stamps[1], 35, -106, 1600)))
    assert t.time.tolist() == [T0, T0 + 60]


def test_disorder_duplicates_and_gaps():
    t = read_track(log("time,lat,lon,alt", (T0 + 120, 35, -106, 1700), (T0, 35, -106, 1500), (T0 + 60, 35, "", 1600),
                       (T0, 35, -106, 1501), ("", 35, -106, 1), (T0 + 180, 35, -106, "n/a"), (T0 + 240, 35, -106, 1900)))
    assert t.time.tolist() == [T0, T0 + 120, T0 + 240]
    assert t.alt.tolist() == [1500, 1700, 1900]


def test_bad_fixes_are_dropped_and_real_climb_is_kept():
    alt = 1500.0 + 120 * np.arange(60)
    alt[[40, 50]] = 0, 45_000
    t = read_track(log("time,lat,lon,alt", *((T0 + 60 * i, 35, -106, a) for i, a in enumerate(alt))))
    assert len(t.alt) == 58 and t.alt.max() == alt[-1]
    # Sparse fixes in a fast fall are far apart, and right.
    fall = np.linspace(20_000, 1_000, 12)
    assert len(read_track(log("time,lat,lon,alt", *((T0 + 600 * i, 35, -106, a) for i, a in enumerate(fall)))).alt) == 12


@pytest.mark.parametrize("name, value", [
    ("T_internal_C", 26.85), ("T_internal_K", 300.0), ("T_internal_F", 80.33), ("t_INTERNAL_c", 26.85),
])
def test_temperature_units_from_the_column_name(name, value):
    s = read_sensors(log(f"time,{name}", (T0, value), (T0 + 1, value)))
    assert s.readings["T_internal"][1] == pytest.approx(300.0, abs=0.01)


@pytest.mark.parametrize("name, value", [
    ("TC3", 26.85), ("TC3", 300.0), ("probe_f", 80.33), ("Probe 1 (°F)", 80.33), ("Temp F", 80.33), ("Temp [K]", 300.0),
    ("Shelf", 26.85), ("Temp (C)", 26.85),
])
def test_temperature_units_of_mapped_columns(name, value):
    s = read_sensors(log(f"time,{name}", (T0, value), (T0 + 1, value)), {"T_internal": name})
    assert s.readings["T_internal"][1] == pytest.approx(300.0, abs=0.01)


def test_cold_kelvin_columns_stay_kelvin():
    """200 K is a real temperature up there; -73 C must not be taken for anything else."""
    s = read_sensors(log("time,T_air_K,T_surface_C", (T0, 140.0, -73.15), (T0 + 1, 140.0, -73.15)))
    assert s.readings["T_air"][1].tolist() == [140, 140] and s.readings["T_surface"][1] == pytest.approx(200)


@pytest.mark.filterwarnings("error")
def test_track_with_temperatures_and_dropouts():
    t = read_track(log("time,lat,lon,alt,T_internal_C,T_skin_hot_C", (T0, 35, -106, 1500, 10, ""),
                       (T0 + 60, "", "", "", 12, ""), (T0 + 120, 35, -106, 1600, "nan", "")))
    assert len(t.time) == 2
    when, value = t.sensors.readings["T_internal"]
    assert when.tolist() == [T0, T0 + 60] and value == pytest.approx([283.15, 285.15])
    assert "T_skin_hot" not in t.sensors.readings  # a column without a single number


def test_mapped_columns_win_over_guessed_ones():
    source = "time,lat,lon,alt,gps_alt", (T0, 35, -106, 1, 1500), (T0 + 60, 35, -106, 2, 1600)
    assert read_track(log(*source), {"alt": "gps_alt"}).alt.tolist() == [1500, 1600]


@pytest.mark.parametrize("source, columns, words", [
    (("lat,lon,alt", (1, 2, 3)), None, "No time column.*lat, lon, alt"),
    (("time,lat,lon", (1, 2, 3)), None, "No column found for alt"),
    (("time,lat,lon,alt", (1, 2, 3, 4)), {"alt": "height"}, "no column 'height'"),
    (("time,lat,lon,alt", (1, 2, 3, 4)), {"T_inside": "alt"}, "'T_inside' is not something to read"),
    (("time,lat,lon,alt", (1, 2, 3, 4)), None, "fewer than two"),
    (("time,lat,lon,alt", ("noon", 2, 3, 4)), None, "No readable times"),
    (("",), None, "could not be read as a CSV"),
    (("a,b", (1, 2), (1, 2, 3, 4)), None, "could not be read as a CSV"),
])
def test_unusable_logs_are_explained(source, columns, words):
    with pytest.raises(FlightDataError, match=words):
        read_track(log(*source), columns)


def test_sensor_file_without_temperatures_is_explained():
    with pytest.raises(FlightDataError, match="T_internal_C"):
        read_sensors(log("time,TC1", (T0, 1), (T0 + 1, 2)))


# ------------------------------------------------------------------- the flown part

WAIT = [1500 + (i % 3) * 8 for i in range(200)]  # three hours on the pad with jittery altitude
RISE = [1500 + 120 * i for i in range(1, 150)]
FALL = [19_400 - 240 * i for i in range(1, 73)]


def test_takeoff_after_a_long_wait():
    t = track(WAIT + RISE)
    assert takeoff_time(t) == pytest.approx(t.time[199], abs=60)


def test_takeoff_ignores_a_hop_before_the_flight():
    """Lifted for a photo to 80 m and pulled down again."""
    t = track(WAIT[:50] + [1540, 1580, 1560, 1510] + WAIT[:50] + RISE)
    assert takeoff_time(t) == pytest.approx(t.time[103], abs=60)


def test_takeoff_of_a_track_that_begins_in_the_air():
    t = track(RISE[40:])
    assert takeoff_time(t) <= t.time[1]


def test_flown_part_ends_at_the_landing():
    waiting_for_the_car = [2_120 + (i % 2) * 6 for i in range(300)]
    t = track(WAIT + RISE + FALL + waiting_for_the_car)
    flown = flown_part(t)
    assert flown.time[0] == pytest.approx(t.time[199], abs=60)
    assert flown.time[-1] == pytest.approx(t.time[200 + 149 + 71], abs=60)
    assert flown.alt[-1] == pytest.approx(2_120, abs=30)


def test_a_track_without_a_flight_is_refused():
    with pytest.raises(FlightDataError, match="no flight"):
        flown_part(track([1500] * 50))


def test_a_tracker_that_reports_zero_height_near_the_ground_does_not_shift_takeoff():
    alt = [400.0] * 5 + [400 + 90 * i for i in range(1, 60)]
    clean = log("time,lat,lon,alt", *((T0 + 60 * i, 35, -106, a) for i, a in enumerate(alt)))
    alt[8] = 0
    glitch = log("time,lat,lon,alt", *((T0 + 60 * i, 35, -106, a) for i, a in enumerate(alt)))
    assert takeoff_time(read_track(glitch)) == takeoff_time(read_track(clean))
