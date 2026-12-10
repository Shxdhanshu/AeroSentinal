"""Tests for the telemetry simulator."""
import pytest

import config
from modules.telemetry import (
    TelemetryConfig, TelemetrySimulator, elapsed_seconds, format_ts, parse_ts,
)
from modules.video_processor import SimulatedVideoSource

SCENARIO = config.SCENARIO_DIR / "sample_day.json"


@pytest.fixture
def records():
    return TelemetrySimulator().generate()


# --- Valid telemetry generation ---------------------------------------------------------

def test_generates_at_least_30_records(records):
    assert len(records) >= 30


def test_all_fields_present_and_typed(records):
    for r in records:
        assert isinstance(r.lat, float) and isinstance(r.lon, float)
        assert r.speed >= 0
        assert 0 <= r.heading < 360
        assert r.zone in config.ZONES


def test_all_monitoring_locations_visited(records):
    assert {r.zone for r in records} == set(config.ZONES)


def test_position_stays_near_property(records):
    # every point within ~150 m of the property origin
    for r in records:
        assert abs(r.lat - config.SIM_BASE_LAT) < 0.0015
        assert abs(r.lon - config.SIM_BASE_LON) < 0.0015


def test_same_seed_gives_same_output():
    a = TelemetrySimulator(TelemetryConfig(seed=7)).generate()
    b = TelemetrySimulator(TelemetryConfig(seed=7)).generate()
    assert a == b


def test_speed_jumps_when_changing_zone(records):
    fpz = config.SIM_FRAMES_PER_ZONE
    moving = records[fpz]  # first frame in the second zone
    hovering = records[fpz + 1]
    assert moving.speed > hovering.speed


# --- Correct timestamps -----------------------------------------------------------------

def test_timestamps_start_at_config_and_step_by_interval(records):
    assert records[0].ts == config.SIM_START_TIME
    assert set(elapsed_seconds([r.ts for r in records])[1:]) == set(
        range(config.SIM_INTERVAL_S, config.SIM_INTERVAL_S * len(records), config.SIM_INTERVAL_S)
    )


def test_timestamps_wrap_past_midnight(records):
    tss = [r.ts for r in records]
    assert "00:00:00" in tss  # default run crosses midnight
    gaps = elapsed_seconds(tss)
    assert all(b > a for a, b in zip(gaps, gaps[1:]))


def test_parse_and_format_roundtrip():
    assert format_ts(parse_ts("23:59:40") + 40) == "00:00:20"


@pytest.mark.parametrize("bad", ["25:00:00", "12:00", "noon", ""])
def test_bad_timestamp_rejected(bad):
    with pytest.raises(ValueError):
        parse_ts(bad)


# --- Valid altitude and battery values --------------------------------------------------

def test_altitude_within_safe_range(records):
    lo, hi = config.SAFE_ALTITUDE_RANGE_M
    assert all(lo <= r.altitude <= hi for r in records)


def test_battery_within_bounds_and_never_increases(records):
    levels = [r.battery for r in records]
    assert all(0 <= b <= 100 for b in levels)
    assert levels == sorted(levels, reverse=True)


def test_battery_never_negative_on_long_flight():
    recs = TelemetrySimulator(TelemetryConfig(num_records=500, battery_drain_per_min=5)).generate()
    assert recs[-1].battery == 0.0


@pytest.mark.parametrize("kwargs", [
    {"interval_s": 0}, {"num_records": 0}, {"battery_start": 120},
    {"cruise_alt_m": 500}, {"route": ["moon_base"]}, {"start_time": "bad"},
])
def test_invalid_config_rejected(kwargs):
    with pytest.raises(ValueError):
        TelemetryConfig(**kwargs)


# --- Frame-to-telemetry association -----------------------------------------------------

def test_one_telemetry_record_per_frame_with_matching_ts():
    frames = list(SimulatedVideoSource(SCENARIO).frames())
    tele = TelemetrySimulator().for_frames(frames)
    assert len(tele) == len(frames)
    for f in frames:
        assert tele[f.frame_id].ts == f.ts
        assert tele[f.frame_id].frame_id == f.frame_id


def test_frame_descriptions_match_telemetry_zone():
    frames = list(SimulatedVideoSource(SCENARIO).frames())
    tele = TelemetrySimulator().for_frames(frames)
    keywords = {"main_gate": "gate", "garage": "garage", "parking": "parking", "restricted_zone": "restricted"}
    for f in frames:
        word = keywords[tele[f.frame_id].zone]
        if "Ford F150 entering" not in f.description:  # vehicle seen at gate during gate watch
            assert word in f.description.lower(), (f.frame_id, f.description)


def test_get_by_timestamp_after_generation():
    sim = TelemetrySimulator()
    recs = sim.generate()
    assert sim.get(recs[5].ts) == recs[5]
    with pytest.raises(KeyError):
        sim.get("03:00:00")


def test_empty_frames_rejected():
    with pytest.raises(ValueError):
        TelemetrySimulator().for_frames([])


# --- Zone overrides and recharge (used by the frame dataset) ----------------------------

def test_zone_override_is_followed():
    zones = ["garage", "restricted_zone", "main_gate"]
    recs = TelemetrySimulator().generate(["10:00:00", "10:01:00", "10:02:00"], zones)
    assert [r.zone for r in recs] == zones


@pytest.mark.parametrize("zones", [["garage"], ["garage", "moon_base"]])
def test_bad_zone_override_rejected(zones):
    with pytest.raises(ValueError):
        TelemetrySimulator().generate(["10:00:00", "10:01:00"], zones)


def test_long_gap_starts_new_mission_with_full_battery():
    recs = TelemetrySimulator().generate(["10:00:00", "10:05:00", "14:00:00"])
    assert recs[1].battery < 100 and recs[2].battery == config.SIM_BATTERY_START
    assert recs[2].speed == 0.0
