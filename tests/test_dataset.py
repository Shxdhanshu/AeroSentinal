"""Tests for the simulated video-frame dataset (data/scenarios/aerosentinel_day.json)."""
import importlib.util
import json
from collections import Counter
from datetime import datetime

import pytest

import config
from modules.video_processor import SimulatedVideoSource

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"
REQUIRED_KEYS = {"frame_id", "ts", "datetime", "mission_id", "time_of_day", "location",
                 "description", "objects", "activity", "tags", "telemetry"}
OBJECT_KEYS = {"label", "color", "make", "model", "activity"}
TELEMETRY_KEYS = {"ts", "lat", "lon", "altitude", "speed", "heading", "battery", "zone"}


@pytest.fixture(scope="module")
def data():
    return json.loads(DATASET.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def frames(data):
    return data["frames"]


def tagged(frames, tag):
    return [f for f in frames if tag in f["tags"]]


# --- Structure ----------------------------------------------------------------------------

def test_at_least_30_frames(data, frames):
    assert len(frames) >= 30 and data["frame_count"] == len(frames)


def test_frame_ids_unique_and_sequential(frames):
    assert [f["frame_id"] for f in frames] == list(range(1, len(frames) + 1))


def test_every_frame_has_required_fields(frames):
    for f in frames:
        assert REQUIRED_KEYS <= f.keys(), f["frame_id"]
        assert f["description"].strip()
        assert f["location"] in config.ZONES
        assert TELEMETRY_KEYS <= f["telemetry"].keys()
        for o in f["objects"]:
            assert OBJECT_KEYS <= o.keys()


def test_loads_through_video_source():
    loaded = list(SimulatedVideoSource(DATASET).frames())
    assert len(loaded) >= 30 and loaded[0].ts == "07:58:00"


# --- Timestamps ---------------------------------------------------------------------------

def test_datetimes_strictly_increasing(frames):
    times = [datetime.fromisoformat(f["datetime"]) for f in frames]
    assert all(b > a for a, b in zip(times, times[1:]))


def test_ts_matches_datetime(frames):
    for f in frames:
        assert datetime.fromisoformat(f["datetime"]).strftime("%H:%M:%S") == f["ts"]


def test_time_of_day_label_correct(frames):
    for f in frames:
        hour = datetime.fromisoformat(f["datetime"]).hour
        night = hour >= config.NIGHT_START_HOUR or hour < config.NIGHT_END_HOUR
        assert f["time_of_day"] == ("night" if night else "day")


# --- Scenario coverage --------------------------------------------------------------------

@pytest.mark.parametrize("tag", ["empty", "people_enter", "people_leave", "gate_person",
                                 "vehicle_enter", "vehicle_leave", "restricted_activity"])
def test_every_scenario_type_present(frames, tag):
    assert tagged(frames, tag), f"no frames tagged {tag}"


def test_day_and_night_activity_present(frames):
    active = [f for f in frames if f["objects"]]
    assert {f["time_of_day"] for f in active} == {"day", "night"}


def test_blue_truck_appears_multiple_times_across_missions(frames):
    trucks = tagged(frames, "blue_truck")
    assert len(trucks) >= 3
    assert len({f["mission_id"] for f in trucks}) >= 3
    enters = [f for f in trucks if "vehicle_enter" in f["tags"]]
    assert len(enters) >= 2  # truck came back after leaving
    for f in trucks:
        truck = next(o for o in f["objects"] if o["label"] == "truck")
        assert (truck["color"], truck["make"], truck["model"]) == ("blue", "Ford", "F150")


def test_people_seen_at_main_gate(frames):
    gate = [f for f in tagged(frames, "gate_person") if f["location"] == "main_gate"]
    assert len(gate) >= config.LOITER_MIN_FRAMES


def test_restricted_activity_happens_in_restricted_zone(frames):
    for f in tagged(frames, "restricted_activity"):
        assert f["location"] in config.RESTRICTED_ZONES


# --- Midnight-crossing event --------------------------------------------------------------

def test_event_crosses_midnight(frames):
    event = tagged(frames, "midnight_event")
    dates = {datetime.fromisoformat(f["datetime"]).date() for f in event}
    assert len(dates) == 2  # starts one day, ends the next
    ids = [f["frame_id"] for f in event]
    assert ids == list(range(ids[0], ids[-1] + 1))  # one unbroken run of frames
    assert len({f["mission_id"] for f in event}) == 1


def test_person_loiters_at_gate_on_both_sides_of_midnight(frames):
    gate = [f for f in tagged(frames, "gate_person") if f["activity"] == "loitering"]
    hours = {datetime.fromisoformat(f["datetime"]).hour for f in gate}
    assert 23 in hours and 0 in hours


# --- Description vs ground truth consistency ----------------------------------------------

def test_description_mentions_location(frames):
    words = {"main_gate": "gate", "garage": "garage", "parking": "parking", "restricted_zone": "restricted"}
    for f in frames:
        assert words[f["location"]] in f["description"].lower(), f["frame_id"]


def test_description_mentions_object_colours(frames):
    for f in frames:
        for o in f["objects"]:
            if o["color"]:
                assert o["color"] in f["description"].lower(), (f["frame_id"], o["color"])


def test_empty_frames_have_no_objects(frames):
    for f in tagged(frames, "empty"):
        assert f["objects"] == []


def test_object_counts_reasonable(frames):
    counts = Counter(o["label"] for f in frames for o in f["objects"])
    assert counts["person"] >= 10 and counts["truck"] >= 5
    assert {"van", "car"} <= counts.keys()


# --- Telemetry association ----------------------------------------------------------------

def test_telemetry_matches_frame_time_and_location(frames):
    for f in frames:
        assert f["telemetry"]["ts"] == f["ts"]
        assert f["telemetry"]["zone"] == f["location"]


def test_telemetry_values_valid(frames):
    lo, hi = config.SAFE_ALTITUDE_RANGE_M
    for f in frames:
        t = f["telemetry"]
        assert lo <= t["altitude"] <= hi
        assert 0 <= t["battery"] <= 100
        assert t["speed"] >= 0 and 0 <= t["heading"] < 360


def test_battery_recharges_between_missions(frames):
    firsts = {}
    for f in frames:
        firsts.setdefault(f["mission_id"], f)
    assert all(f["telemetry"]["battery"] == config.SIM_BATTERY_START for f in firsts.values())
    for mission in firsts:
        levels = [f["telemetry"]["battery"] for f in frames if f["mission_id"] == mission]
        assert levels == sorted(levels, reverse=True)


# --- Reproducibility ----------------------------------------------------------------------

def _load_builder():
    spec = importlib.util.spec_from_file_location("build_dataset", config.DATA_DIR / "build_dataset.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_rebuild_matches_committed_file(data):
    assert _load_builder().build() == data


def test_build_is_deterministic():
    builder = _load_builder()
    assert builder.build() == builder.build()
