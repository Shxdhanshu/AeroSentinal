"""Alert engine: normal, suspicious and emergency scenarios, duplicates, thresholds, determinism."""
import copy

import pytest

import config
from modules.alerts import AlertEngine
from modules.context import ContextManager
from modules.models import Alert, Detection, Frame, Severity, Telemetry
from modules.pipeline import run_analysis

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"
TRUCK = dict(color="blue", make="Ford", model="F150")
REQUIRED = {"alert_id", "ts", "category", "severity", "location", "event_id", "explanation", "recommended_action"}


def det(label, color=None, action=None, **extra):
    return Detection(frame_id=0, label=label, attributes={"color": color, "action": action, **extra})


class Harness:
    def __init__(self, rules=None):
        self.ctx = ContextManager(session_date="2026-12-09")
        self.engine = AlertEngine(rules=rules, session_date="2026-12-09")
        self.fid = 0

    def frame(self, ts, zone, *dets, altitude=45.0, battery=90.0):
        self.fid += 1
        t = Telemetry(ts=ts, lat=22.25, lon=84.9, altitude=altitude, speed=0.1, heading=0, battery=battery, zone=zone)
        update = self.ctx.process_frame(Frame(self.fid, ts), t, list(dets))
        return self.engine.evaluate(self.fid, ts, self.ctx.clock.last, t, update, self.ctx)

    def finish(self):
        return self.engine.evaluate(self.fid, "23:59:59", self.ctx.clock.last, None,
                                    {"closed": self.ctx.finalize()}, self.ctx)

    @property
    def alerts(self) -> list[Alert]:
        return self.engine.alerts

    def of(self, category):
        return [a for a in self.alerts if a.category == category]


def rules_with(**changes):
    rules = copy.deepcopy(config.ALERT_RULES)
    for path, value in changes.items():
        rule, key = path.split("__")
        rules[rule][key] = value
    return rules


# --- Normal: no alerts ---------------------------------------------------------------------

def test_quiet_patrol_raises_nothing():
    h = Harness()
    for i, zone in enumerate(["main_gate", "garage", "parking", "restricted_zone"]):
        h.frame(f"10:0{i}:00", zone)
    h.finish()
    assert h.alerts == []


def test_daytime_person_at_gate_is_not_loitering_alert():
    h = Harness()
    for ts in ["12:00:00", "12:01:00", "12:02:00", "12:03:00", "12:04:00"]:
        h.frame(ts, "main_gate", det("person", "navy", "stationary"))
    assert h.of("night_gate_loitering") == []


def test_single_vehicle_entry_and_parked_vehicle_raise_nothing():
    h = Harness()
    h.frame("08:00:00", "main_gate", det("truck", action="entering", **TRUCK))
    h.frame("08:01:00", "garage", det("truck", action="stationary", **TRUCK))
    h.frame("23:30:00", "garage", det("truck", action="stationary", **TRUCK))  # parked at night = fine
    h.finish()
    assert h.alerts == []


def test_safe_altitude_and_good_battery_raise_nothing():
    h = Harness()
    for i, alt in enumerate([20.0, 45.0, 120.0]):
        h.frame(f"10:0{i}:00", "garage", altitude=alt, battery=50)
    assert h.alerts == []


# --- Suspicious ----------------------------------------------------------------------------

def test_night_loitering_fires_once_with_explanation():
    h = Harness()
    for ts in ["23:30:00", "23:31:00", "23:32:00", "23:33:00", "23:34:00", "23:35:00"]:
        h.frame(ts, "main_gate", det("person", "black", "stationary"))
    loiter = h.of("night_gate_loitering")
    assert len(loiter) == 1  # 6 frames, one ongoing event, one alert
    a = loiter[0]
    assert a.severity == Severity.HIGH and a.location == "main_gate" and a.ts == "23:33:00"
    assert a.event_id == 1 and "3 min" in a.explanation and "4 frames" in a.explanation
    assert a.evidence["stay_s"] == 180


def test_loitering_needs_enough_time_and_frames():
    h = Harness()
    h.frame("23:30:00", "main_gate", det("person", "black", "stationary"))
    h.frame("23:33:00", "main_gate", det("person", "black", "stationary"))  # 180 s but only 2 frames
    assert h.of("night_gate_loitering") == []


def test_restricted_entry_after_hours_is_high():
    h = Harness()
    h.frame("21:00:00", "restricted_zone", det("person", "red", "moving"))
    a = h.of("restricted_zone_entry")[0]
    assert a.severity == Severity.HIGH and "outside working hours" in a.explanation


def test_restricted_entry_in_work_hours_is_low():
    h = Harness()
    h.frame("15:33:00", "restricted_zone", det("person", "yellow", "stationary"))
    assert h.of("restricted_zone_entry")[0].severity == Severity.LOW


def test_repeated_vehicle_with_stated_identity_is_medium():
    h = Harness()
    h.frame("08:00:00", "main_gate", det("truck", action="entering", **TRUCK))
    h.frame("08:01:00", "garage", det("truck", action="stationary", **TRUCK))
    h.frame("15:00:00", "main_gate", det("truck", action="entering", **TRUCK))
    h.frame("15:01:00", "parking", det("truck", action="stationary", **TRUCK))
    a = h.of("repeated_vehicle")
    assert len(a) == 1 and a[0].severity == Severity.MEDIUM
    assert a[0].evidence["entry_count"] == 2 and "08:00:00, 15:00:00" in a[0].explanation


def test_repeated_vehicle_colour_only_is_low_with_caveat():
    h = Harness()
    for ts in ["08:00:00", "12:00:00"]:
        h.frame(ts, "main_gate", det("van", "white", "entering"))
    h.finish()
    a = h.of("repeated_vehicle")[0]
    assert a.severity == Severity.LOW and "different vehicles" in a.explanation


def test_unidentified_vehicles_never_counted_as_repeat():
    h = Harness()
    for ts in ["08:00:00", "12:00:00", "15:00:00"]:
        h.frame(ts, "main_gate", det("car", None, "entering"))
    h.finish()
    assert h.of("repeated_vehicle") == []


def test_night_vehicle_movement_alone_is_high():
    h = Harness()
    h.frame("01:00:00", "parking", det("truck", action="moving", **TRUCK))
    assert h.of("night_vehicle_movement")[0].severity == Severity.HIGH


# --- Emergency -----------------------------------------------------------------------------

def _intrusion(h):
    for ts in ["23:55:00", "23:56:00", "23:57:00", "23:58:00"]:
        h.frame(ts, "main_gate", det("person", "black", "stationary"))
    h.frame("00:02:00", "restricted_zone", det("person", "black", "moving"))


def test_loiterer_entering_restricted_zone_is_critical():
    h = Harness()
    _intrusion(h)
    a = h.of("restricted_zone_entry")[0]
    assert a.severity == Severity.CRITICAL
    assert a.evidence["prior_alert_ids"] == [h.of("night_gate_loitering")[0].alert_id]
    assert a.dt == "2026-12-10T00:02:00"  # after midnight, next day


def test_vehicle_leaving_after_intrusion_is_critical_and_not_duplicated():
    h = Harness()
    _intrusion(h)
    h.frame("00:05:00", "parking", det("truck", action="moving", **TRUCK))
    h.frame("00:06:00", "main_gate", det("truck", action="leaving", **TRUCK))  # same trip, new zone
    moves = h.of("night_vehicle_movement")
    assert len(moves) == 1 and moves[0].severity == Severity.CRITICAL
    assert moves[0].evidence["related_alert_ids"]


def test_critically_low_altitude():
    h = Harness()
    h.frame("10:00:00", "garage", altitude=8.0)
    a = h.of("unsafe_altitude")[0]
    assert a.severity == Severity.CRITICAL and a.event_id is None and "collision" in a.explanation


def test_altitude_episode_alerts_once_and_rearms():
    h = Harness()
    for i, alt in enumerate([15.0, 14.0, 13.0, 45.0, 140.0]):
        h.frame(f"10:0{i}:00", "garage", altitude=alt)
    alts = h.of("unsafe_altitude")
    assert [a.evidence["altitude_m"] for a in alts] == [15.0, 140.0]
    assert all(a.severity == Severity.HIGH for a in alts)


def test_altitude_escalates_within_episode():
    h = Harness()
    for i, alt in enumerate([15.0, 9.0, 8.0]):
        h.frame(f"10:0{i}:00", "garage", altitude=alt)
    assert [a.severity for a in h.of("unsafe_altitude")] == [Severity.HIGH, Severity.CRITICAL]


def test_battery_warning_then_critical_then_rearm_after_recharge():
    h = Harness()
    for i, b in enumerate([25, 19, 18, 9, 8, 100, 15]):
        h.frame(f"10:0{i}:00", "garage", battery=b)
    assert [(a.severity.value, a.evidence["battery_pct"]) for a in h.of("low_battery")] == [
        ("HIGH", 19), ("CRITICAL", 9), ("HIGH", 15)]


# --- Configuration -------------------------------------------------------------------------

def test_thresholds_are_configurable():
    h = Harness(rules_with(night_gate_loitering__min_duration_s=60, night_gate_loitering__min_frames=2))
    h.frame("23:30:00", "main_gate", det("person", "black", "stationary"))
    h.frame("23:31:00", "main_gate", det("person", "black", "stationary"))
    assert len(h.of("night_gate_loitering")) == 1


def test_rules_can_be_disabled():
    h = Harness(rules_with(unsafe_altitude__enabled=False))
    h.frame("10:00:00", "garage", altitude=5.0)
    assert h.alerts == []


def test_severity_is_configurable():
    h = Harness(rules_with(restricted_zone_entry__severity_after_hours="CRITICAL"))
    h.frame("21:00:00", "restricted_zone", det("person", "red", "moving"))
    assert h.alerts[0].severity == Severity.CRITICAL


def test_engine_does_not_mutate_config():
    before = copy.deepcopy(config.ALERT_RULES)
    AlertEngine(rules=config.ALERT_RULES).rules["unsafe_altitude"]["min_m"] = 999
    assert config.ALERT_RULES == before


# --- Output format -------------------------------------------------------------------------

def test_every_alert_has_required_fields_and_valid_severity():
    h = Harness()
    _intrusion(h)
    h.frame("00:05:00", "parking", det("truck", action="moving", **TRUCK), altitude=5.0, battery=5)
    assert len(h.alerts) >= 4
    for a in h.alerts:
        d = a.to_dict()
        assert REQUIRED <= d.keys()
        assert d["severity"] in {"LOW", "MEDIUM", "HIGH", "CRITICAL"}
        assert d["explanation"] and d["recommended_action"]
    assert [a.alert_id for a in h.alerts] == list(range(1, len(h.alerts) + 1))


def test_people_described_by_clothing_not_bare_colour():
    h = Harness()
    h.frame("21:00:00", "restricted_zone", det("person", "black", "moving"))
    assert "person in black clothing" in h.alerts[0].explanation
    assert "black person" not in h.alerts[0].explanation


# --- Full dataset --------------------------------------------------------------------------

@pytest.fixture(scope="module")
def day():
    return run_analysis(DATASET).alerts


def test_dataset_alerts_match_story(day):
    got = [(a.ts, a.severity.value, a.category, a.location) for a in day.alerts]
    assert got == [
        ("15:32:00", "MEDIUM", "repeated_vehicle", "main_gate"),
        ("15:33:00", "LOW", "restricted_zone_entry", "restricted_zone"),
        ("23:58:00", "HIGH", "night_gate_loitering", "main_gate"),
        ("00:02:00", "CRITICAL", "restricted_zone_entry", "restricted_zone"),
        ("00:05:00", "CRITICAL", "night_vehicle_movement", "parking"),
    ]


def test_dataset_morning_and_evening_are_quiet(day):
    assert not [a for a in day.alerts if a.ts < "15:00:00" and a.dt.startswith("2026-12-09")]
    assert not [a for a in day.alerts if "19:00:00" <= a.ts < "23:00:00"]


def test_dataset_is_deterministic():
    a = [x.to_dict() for x in run_analysis(DATASET).alerts.alerts]
    b = [x.to_dict() for x in run_analysis(DATASET).alerts.alerts]
    assert a == b
