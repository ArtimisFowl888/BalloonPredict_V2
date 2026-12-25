"""The command line, called the way the ``shab`` program calls it."""

import json

import pandas as pd
import pytest

from shab import config
from shab.cli import main
from shab.simulate import run


def shab(capsys, *args):
    code = main([str(a) for a in args])
    out = capsys.readouterr()
    return code, out.out, out.err


@pytest.fixture
def track_file(tmp_path, calm, plan):
    """The log of a flight that really had absorptivity 0.85, with a temperature sensor called TC1 in Fahrenheit."""
    table = run(plan(absorptivity=0.85), calm).nominal["A"].table()
    log = table[["time", "lat", "lon", "altitude_m"]].assign(**{"TC1 (F)": table.T_internal_C * 1.8 + 32})
    log.to_csv(tmp_path / "track.csv", index=False)
    return tmp_path / "track.csv"


def test_run(capsys, mission_file, tmp_path):
    code, out, err = shab(capsys, "run", mission_file, "--out", tmp_path / "out")
    assert (code, err) == (0, "")
    assert "13 flights" in out and "/12" in out and "06-21T14:00" in out and "06-22T0" in out
    assert out.count("wrote") == len(list((tmp_path / "out").iterdir())) == 5
    assert json.loads((tmp_path / "out" / "summary.json").read_text())["balloons"]["A"]["status"] == "landed"


def test_run_options(capsys, mission_file):
    _, plain, _ = shab(capsys, "run", mission_file, "--members", 0)
    assert "1 flights" in plain and "/12" not in plain
    _, heavy, _ = shab(capsys, "run", mission_file, "--members", 0, "--set", "payload_mass=30", "--set", "diameter = 5")
    assert "never became buoyant" in heavy
    _, sweep, _ = shab(capsys, "run", mission_file, "--members", 0, "--sweep", "payload_mass=0.5,1.5")
    light, loaded = (float(line.split()[4]) for line in sweep.splitlines() if "payload_mass=" in line)
    assert light > loaded + 0.3  # float altitude in km
    _, other, _ = shab(capsys, "run", mission_file, "--members", 0, "--forecast", mission_file.parent / "calm.nc")
    assert other.splitlines()[1] == plain.splitlines()[1]


def test_run_several_days_needs_a_forecast_that_long(capsys, mission_file):
    code, _, err = shab(capsys, "run", mission_file, "--days", 3)
    assert code == 1 and "A 2024-06-22" in err and "outside the forecast" in err


def test_track_replays_a_flight(capsys, mission_file, track_file, tmp_path):
    code, out, err = shab(capsys, "track", mission_file, "--replay", track_file, "--speed", 40_000, "--every", 60, "--members", 5, "--out", tmp_path / "out")
    lines = [line for line in out.splitlines() if "Z A " in line]
    assert (code, err) == (0, "") and ", lands 06-22T0" in lines[-1] and "5 of 5" in lines[-1]
    assert (tmp_path / "out" / "summary.json").exists()


def test_track_explains_what_is_missing(capsys, mission_file, monkeypatch):
    monkeypatch.delenv("SHAB_APRSFI_KEY", raising=False)
    for args, words in (([], "--call"), (["--call", "B=KI5ABC-7"], "'B'"), (["--call", "A="], "callsign"),
                        (["--call", "A=KI5ABC-7", "--source", "aprs.fi"], "key")):
        code, _, err = shab(capsys, "track", mission_file, *args)
        assert code == 1 and words in err, err


def test_compare(capsys, mission_file, track_file, tmp_path):
    code, out, _ = shab(capsys, "compare", mission_file, track_file, "--column", "T_internal=TC1 (F)",
                        "--set", "absorptivity=0.85", "--out", tmp_path / "table.csv")
    assert code == 0 and "float altitude" in out
    row = next(line.split() for line in out.splitlines() if "T_internal" in line and "float" in line)
    assert abs(float(row[2])) < 0.2  # mean error of the right model
    table = pd.read_csv(tmp_path / "table.csv")
    assert {"model_altitude_m", "T_internal_C", "model_T_internal_C", "implied_T_internal_C"} <= set(table)


def test_compare_with_a_separate_sensor_file(capsys, mission_file, track_file, tmp_path):
    log = pd.read_csv(track_file)
    log[["time", "TC1 (F)"]].to_csv(tmp_path / "sensors.csv", index=False)
    log[["time", "lat", "lon", "altitude_m"]].rename(columns={"altitude_m": "gps"}).to_csv(tmp_path / "gps.csv", index=False)
    code, out, _ = shab(capsys, "compare", mission_file, tmp_path / "gps.csv", "--sensors", tmp_path / "sensors.csv",
                        "--column", "alt=gps", "--column", "T_internal=TC1 (F)")
    assert code == 0 and "T_internal" in out
    code, out, _ = shab(capsys, "compare", mission_file, track_file)
    assert code == 0 and "--column T_internal=NAME" in out


def test_fit(capsys, mission_file, track_file, tmp_path):
    code, out, _ = shab(capsys, "fit", mission_file, track_file, "--column", "T_internal=TC1 (F)",
                        "--parameters", "absorptivity", "--out", tmp_path / "fit.toml")
    assert code == 0 and "Misfit" in out
    found = config.tomllib.loads((tmp_path / "fit.toml").read_text())
    assert found["parameters"]["absorptivity"] == pytest.approx(0.85, abs=0.01)


def test_the_example_runs(capsys, example):
    code, out, _ = shab(capsys, "run", example / "mission.toml", "--members", 0)
    assert code == 0 and "SHAB14-V" in out
    code, out, _ = shab(capsys, "compare", example / "mission.toml", example / "track.csv")
    assert code == 0 and "landing distance" in out


def test_params_lists_what_can_be_tuned(capsys):
    code, out, _ = shab(capsys, "params")
    assert code == 0 and "absorptivity" in out and "[wind]" in out and "launch_time" not in out


@pytest.mark.parametrize("args, words", [
    (["--set", "diametre=6"], "Did you mean 'diameter'"),
    (["--set", "diameter"], "NAME=VALUE"),
    (["--set", "diameter=big"], "not a number"),
    (["--set", "diameter=900"], "sensible range"),
    (["--set", "launch_lat=36"], "launch_lat"),
    (["--sweep", "payload_mass=1,x"], "not a number"),
    (["--sweep", "payload_mass"], "NAME=VALUE"),
    (["--members", "-3"], "members"),
    (["--forecast", "nowhere.nc"], "Forecast file not found"),
])
def test_mistakes_end_with_one_line_and_code_1(capsys, mission_file, args, words):
    code, _, err = shab(capsys, "run", mission_file, *args)
    assert code == 1 and err.startswith("error: ") and words in err and err.count("\n") == 1


def test_missing_or_broken_files(capsys, mission_file, track_file, tmp_path):
    (tmp_path / "empty.csv").touch()
    for args, words in ((("run", "nowhere.toml"), "Mission file not found"),
                        (("compare", mission_file, "nowhere.csv"), "nowhere.csv"),
                        (("compare", mission_file, tmp_path / "empty.csv"), "CSV"),
                        (("compare", mission_file, track_file, "--column", "T_internal=TC9"), "no column 'TC9'"),
                        (("compare", mission_file, track_file, "--balloon", "Z"), "'Z'"),
                        (("fit", mission_file, track_file, "--balloon", "Z"), "'Z'"),
                        (("fit", mission_file, track_file, "--parameters", "size"), "Unknown parameter 'size'"),
                        (("download",), "--lat")):
        code, _, err = shab(capsys, *args)
        assert code == 1 and err.startswith("error: ") and words in err, args


def test_wrong_usage_exits_with_code_2(capsys):
    for args in ([], ["fly"], ["run"], ["run", "x.toml", "--members", "many"]):
        with pytest.raises(SystemExit) as stop:
            main(args)
        assert stop.value.code == 2
