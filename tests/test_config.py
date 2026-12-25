"""Mission files: what is accepted, what is refused, and how uncertainty is drawn."""

import datetime

import numpy as np
import pytest

from shab import config, params
from shab.config import DEFAULT_SPREAD, Balloon, Mission, Spread, from_dict, outlook, sweep
from shab.forecast import to_epoch
from shab.params import ParameterError

BALLOON = {"name": "A", "launch": "2024-06-21T14:00Z", "lat": 35, "lon": -106, "elevation": 1500}


def raw(**changes):
    return {"balloon": [BALLOON], **changes}


def test_the_example_mission(example):
    mission = config.load(example / "mission.toml")
    (balloon,) = mission.balloons
    row = mission.base(balloon)[0]
    assert mission.forecast_file == str(example / "forecast.nc")
    assert balloon.launch == to_epoch("2022-08-22T14:37Z") == row["launch_time"]
    assert (row["payload_mass"], row["launch_elevation"], row["launch_lat"]) == (0.7, 1500, 34.6427)
    assert mission.spread == {**DEFAULT_SPREAD, "payload_mass": Spread(0.02), "launch_time": Spread(half=600)}


def test_balloon_beats_parameters_beats_preset_beats_default():
    mission = from_dict(raw(preset="earthshab", parameters={"drag_ascent": 1.1, "diameter": 5},
                            balloon=[{**BALLOON, "diameter": 4}, {**BALLOON, "name": "B"}]))
    a, b = (mission.base(x)[0] for x in mission.balloons)
    assert (a["diameter"], b["diameter"]) == (4, 5)
    assert a["drag_ascent"] == 1.1                          # the preset says 2.25
    assert a["legacy_physics"] == 1 and a["envelope_mass"] == params.BY_NAME["envelope_mass"].default


@pytest.mark.parametrize("launch, epoch", [
    ("2024-06-21T14:00:00Z", 1_718_978_400), ("2024-06-21 08:00-06:00", 1_718_978_400), ("2024-06-21T14:00", 1_718_978_400),
    (datetime.datetime(2024, 6, 21, 14), 1_718_978_400), (1_718_978_400, 1_718_978_400),
    (datetime.datetime(2024, 6, 21, 8, tzinfo=datetime.timezone(datetime.timedelta(hours=-6))), 1_718_978_400),
])
def test_launch_times(launch, epoch):
    assert from_dict(raw(balloon=[{**BALLOON, "launch": launch}])).balloons[0].launch == epoch


@pytest.mark.parametrize("wrong, words", [
    (raw(parameters={"diametre": 6}), "Did you mean 'diameter'"),
    (raw(balloon=[{**BALLOON, "paylod_mass": 1}]), "Did you mean 'payload_mass'"),
    (raw(monte_carlo={"spread": {"absorbtivity": 0.1}}), "Did you mean 'absorptivity'"),
    (raw(monte_carlo={"spread": {"diameter": {"sd": 0.1}}}), "sd"),
    (raw(monte_carlo={"spread": {"diameter": {"std": 0.1, "half": 0.1}}}), "either"),
    (raw(monte_carlo={"spread": {"diameter": "wide"}}), "not a number"),
    (raw(simulation={"steps": 5}), "steps"),
    (raw(forecasts={"file": "x"}), "forecasts"),
    (raw(forecast={"path": "x"}), "path"),
    (raw(preset="nasa"), "Unknown preset"),
    (raw(parameters={"diameter": "six"}), "diameter = 'six' is not a number"),
    (raw(simulation={"hours": "all day"}), "not a number"),
    (raw(simulation={"hours": 0}), "hours"),
    (raw(simulation={"step_s": 60}), "step_s"),
    (raw(simulation={"step_s": 10, "output_s": 5}), "output_s"),
    (raw(monte_carlo={"members": -1}), "members"),
    (raw(parameters={"diameter": 600}), "sensible range"),
    (raw(parameters={"diameter": float("nan")}), "sensible range"),
    (raw(parameters={"launch_elevation": 1200}), "launch_elevation"),
    (raw(balloon=[]), "no balloons"),
    (raw(balloon=BALLOON), r"\[\[balloon\]\]"),
    (raw(balloon=[BALLOON, BALLOON]), "own name"),
    (raw(balloon=[{"name": "A", "lat": 35}]), "A is missing elevation, launch, lon"),
    (raw(balloon=[{**BALLOON, "launch": "tomorrow"}]), "tomorrow"),
    (raw(balloon=[{**BALLOON, "launch": datetime.date(2024, 6, 21)}]), "launch time"),
    (raw(balloon=[{**BALLOON, "lat": "north"}]), "A: lat"),
    (raw(balloon=[{**BALLOON, "lat": 95}]), "launch_lat"),
])
def test_mistakes_are_named(wrong, words):
    with pytest.raises(ParameterError, match=words):
        from_dict(wrong).rows(2)


def test_files_that_cannot_be_read(tmp_path):
    with pytest.raises(ParameterError, match="not found"):
        config.load(tmp_path / "no.toml")
    (tmp_path / "bad.toml").write_text("[parameters\ndiameter = 6")
    with pytest.raises(ParameterError, match="not valid TOML"):
        config.load(tmp_path / "bad.toml")


def test_forecast_path_is_looked_up_next_to_the_mission_first(tmp_path, monkeypatch):
    folder = tmp_path / "missions"
    folder.mkdir()
    monkeypatch.chdir(tmp_path)
    mission = folder / "m.toml"
    mission.write_text('forecast = { file = "f.nc" }\n[[balloon]]\nlaunch = 2024-06-21T14:00:00Z\nlat = 1\nlon = 2\nelevation = 3\n')
    assert config.load(mission).forecast_file == "f.nc"  # not there yet: relative to where you are
    (folder / "f.nc").touch()
    assert config.load(mission).forecast_file == str(folder / "f.nc")
    assert config.load(mission).balloons[0].name == "balloon 1"


# ----------------------------------------------------------------- uncertainty


def test_first_row_of_every_balloon_is_the_plan():
    mission = from_dict(raw(balloon=[BALLOON, {**BALLOON, "name": "B", "diameter": 5}]))
    rows = mission.rows(20)
    assert len(rows) == 42
    for i, balloon in ((0, mission.balloons[0]), (21, mission.balloons[1])):
        assert rows[i] == mission.base(balloon)[0]
        assert rows[i]["wind_error"] == 0 < rows[i + 1]["wind_error"]
        assert len(set(rows[i:i + 21]["volume_factor"])) == 21
        assert (rows[i:i + 21]["diameter"] == rows[i]["diameter"]).all()  # not in the spread


def test_spread_is_drawn_as_asked():
    spread = {"payload_mass": 0.1, "absorptivity": 0.0, "launch_time": {"half": 900}, "volume_factor": 0.0}
    mission = from_dict(raw(monte_carlo={"spread": spread, "seed": 3}))
    rows = mission.rows(4000)[1:]
    assert rows["payload_mass"].std() == pytest.approx(0.1, rel=0.05)
    assert rows["payload_mass"].mean() == pytest.approx(params.BY_NAME["payload_mass"].default, abs=0.01)
    late = rows["launch_time"] - BALLOON_LAUNCH
    assert abs(late).max() <= 900 and late.std() == pytest.approx(900 / 3 ** 0.5, rel=0.05)
    assert (rows["absorptivity"] == params.BY_NAME["absorptivity"].default).all()
    assert rows["drag_ascent"].std() == pytest.approx(DEFAULT_SPREAD["drag_ascent"].std, rel=0.05)
    np.testing.assert_array_equal(rows, mission.rows(4000)[1:])
    assert not np.array_equal(rows, mission.with_(seed=4).rows(4000)[1:])


BALLOON_LAUNCH = to_epoch(BALLOON["launch"])


def test_drawn_values_stay_physical():
    rows = from_dict(raw(monte_carlo={"spread": {"absorptivity": 0.5, "payload_mass": 5}})).rows(500)
    assert rows["absorptivity"].min() >= 0.05 and rows["absorptivity"].max() == 1.0
    assert rows["payload_mass"].min() == 0.0


# --------------------------------------------------------------------- planning


def test_outlook_repeats_every_launch_each_day():
    mission = outlook(from_dict(raw(balloon=[BALLOON, {**BALLOON, "name": "B", "launch": "2024-06-21T15:00Z"}])), 3)
    assert [b.name for b in mission.balloons][:3] == ["A 2024-06-21", "B 2024-06-21", "A 2024-06-22"]
    assert [b.launch - BALLOON_LAUNCH for b in mission.balloons] == [0, 3600, 86_400, 90_000, 172_800, 176_400]


def test_sweep_changes_one_thing():
    mission = sweep(from_dict(raw(balloon=[{**BALLOON, "payload_mass": 2, "diameter": 5}])), "payload_mass", [0.5, 1])
    assert [b.name for b in mission.balloons] == ["A payload_mass=0.5", "A payload_mass=1"]
    assert [mission.base(b)["payload_mass"][0] for b in mission.balloons] == [0.5, 1.0]
    assert {mission.base(b)["diameter"][0] for b in mission.balloons} == {5.0}
    with pytest.raises(ParameterError, match="launch_elevation"):  # it would have been ignored without a word
        sweep(mission, "launch_elevation", [0, 1000])


def test_parameter_table_is_consistent():
    for s in params.SPECS:
        assert s.low <= s.default <= s.high, s.name
    row = params.make({"diameter": 3})[0]
    assert params.as_dict(row)["diameter"] == 3 and set(params.as_dict(row)) == set(params.NAMES)
    assert Mission([Balloon("A", 0, 0, 0, 0)]).base(Balloon("A", 0, 0, 0, 0))["volume_factor"] == params.BY_NAME["volume_factor"].default
