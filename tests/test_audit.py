"""Testing audit: one group per audited area. Every test records its expected and actual result
(pytest record_property -> JUnit XML) so tests/audit_report.py can build a report from the real run.

Pattern in every test: compute the actual value, record expected/actual, THEN assert. A failing test
therefore still reports what actually happened.
"""
import json

import pytest

import config
from modules.agent import SecurityAgent
from modules.alerts import AlertEngine
from modules.context import ContextManager
from modules.database import Database
from modules.detection import SimulatedDetector, detection_record
from modules.events import classify_activity
from modules.llm_client import LLMClient
from modules.models import Activity, Detection, Frame, Severity, Telemetry
from modules.pipeline import run_analysis, run_scenario
from modules.telemetry import TelemetryConfig, TelemetrySimulator, elapsed_seconds
from modules.video_processor import SimulatedVideoSource

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"
S = "aerosentinel_day"
TRUCK = dict(color="blue", make="Ford", model="F150")


@pytest.fixture
def check(record_property):
    def _check(category: str, expected: str, actual) -> None:
        record_property("category", category)
        record_property("expected", expected)
        record_property("actual", actual if isinstance(actual, str) else json.dumps(actual, default=str))
    return _check


@pytest.fixture(scope="module")
def day_db(tmp_path_factory):
    db = Database(tmp_path_factory.mktemp("audit") / "audit.db")
    db.init_schema()
    run_scenario(DATASET, db)
    yield db
    db.close()


def det(label, color=None, action=None, **extra):
    return Detection(frame_id=0, label=label, attributes={"color": color, "action": action, **extra})


def tele(ts, zone="main_gate", altitude=45.0, battery=90.0):
    return Telemetry(ts=ts, lat=22.25, lon=84.9, altitude=altitude, speed=0.1, heading=0, battery=battery, zone=zone)


class Run:
    """Feeds frames through context + alert engine, like the pipeline does."""

    def __init__(self):
        self.ctx = ContextManager(session_date="2026-12-09")
        self.engine = AlertEngine(session_date="2026-12-09")
        self.fid = 0

    def frame(self, ts, zone, *dets, altitude=45.0, battery=90.0):
        self.fid += 1
        t = tele(ts, zone, altitude, battery)
        update = self.ctx.process_frame(Frame(self.fid, ts), t, list(dets))
        self.engine.evaluate(self.fid, ts, self.ctx.clock.last, t, update, self.ctx)
        return update

    def finish(self):
        self.engine.evaluate(self.fid, "23:59:59", self.ctx.clock.last, None, {"closed": self.ctx.finalize()}, self.ctx)

    def alerts(self, category):
        return [a for a in self.engine.alerts if a.category == category]


# =========================================================================================
# 1. Telemetry generation
# =========================================================================================

def test_telemetry_generates_valid_records(check):
    recs = TelemetrySimulator().generate()
    lo, hi = config.SAFE_ALTITUDE_RANGE_M
    actual = {"records": len(recs), "zones": sorted({r.zone for r in recs}),
              "altitude_ok": all(lo <= r.altitude <= hi for r in recs),
              "battery_ok": all(0 <= r.battery <= 100 for r in recs)}
    check("1. Telemetry generation", "32 records, all 4 zones, altitude 20-120 m, battery 0-100%", actual)
    assert actual == {"records": 32, "zones": sorted(config.ZONES), "altitude_ok": True, "battery_ok": True}


def test_telemetry_rejects_out_of_order_times(check):
    try:
        elapsed_seconds(["10:00:00", "09:59:00"])
        actual = "accepted (treated 09:59 as next day)"
    except ValueError as exc:
        actual = f"ValueError: {exc}"
    check("1. Telemetry generation", "ValueError: a small step back in time is an ordering error, not midnight", actual)
    assert actual.startswith("ValueError")


def test_telemetry_midnight_step_is_forward(check):
    actual = elapsed_seconds(["23:59:40", "00:00:00", "00:00:20"])
    check("1. Telemetry generation", "[0, 20, 40] seconds across midnight", actual)
    assert actual == [0, 20, 40]


def test_telemetry_invalid_config_rejected(check):
    errors = []
    for kwargs in ({"interval_s": 0}, {"battery_start": 150}, {"cruise_alt_m": 5}, {"route": ["moon"]}):
        try:
            TelemetryConfig(**kwargs)
            errors.append("accepted")
        except ValueError:
            errors.append("rejected")
    check("1. Telemetry generation", "all 4 invalid configs rejected", errors)
    assert errors == ["rejected"] * 4


# =========================================================================================
# 2. Frame processing
# =========================================================================================

def test_frames_load_in_order_with_ids(check):
    frames = list(SimulatedVideoSource(DATASET).frames())
    actual = {"count": len(frames), "ids_sequential": [f.frame_id for f in frames] == list(range(1, len(frames) + 1)),
              "first": frames[0].ts, "last": frames[-1].ts}
    check("2. Frame processing", "41 frames, ids 1..41, 07:58:00 to 00:09:00", actual)
    assert actual == {"count": 41, "ids_sequential": True, "first": "07:58:00", "last": "00:09:00"}


def test_pipeline_processes_every_frame(check):
    r = run_analysis(DATASET)
    actual = {"frames_processed": len(r.frames), "with_telemetry": sum(f.telemetry is not None for f in r.frames)}
    check("2. Frame processing", "41 frames processed, 41 with telemetry", actual)
    assert actual == {"frames_processed": 41, "with_telemetry": 41}


def test_missing_scenario_file_fails_cleanly(check, tmp_path):
    try:
        list(SimulatedVideoSource(tmp_path / "nope.json").frames())
        actual = "no error"
    except FileNotFoundError as exc:
        actual = f"FileNotFoundError: {exc.__class__.__name__}"
    check("2. Frame processing", "FileNotFoundError", actual)
    assert actual.startswith("FileNotFoundError")


# =========================================================================================
# 3. Object detection output
# =========================================================================================

@pytest.mark.parametrize("text, expected", [
    ("Blue Ford F150 pickup truck entering through the main gate", [("truck", "blue", "entering")]),
    ("Two employees walking from the parking area", [("person", None, "moving"), ("person", None, "moving")]),
    ("Person in grey hoodie standing at the gate", [("person", "gray", "stationary")]),
    ("Garage door closed, no vehicles outside", []),
])
def test_detection_output(check, text, expected):
    dets = SimulatedDetector().detect(Frame(1, "12:00:00", text))
    actual = [(d.label, d.attributes["color"], d.attributes["action"]) for d in dets]
    check("3. Object detection output", f"{text!r} -> {expected}", actual)
    assert actual == expected


def test_detection_record_structure(check):
    rec = detection_record(Frame(5, "01:00:00", "Parking area empty"), [], "simulated")
    actual = {k: rec[k] for k in ("frame_id", "object_count", "no_objects", "detections")}
    check("3. Object detection output", "empty frame kept: object_count 0, no_objects true", actual)
    assert actual == {"frame_id": 5, "object_count": 0, "no_objects": True, "detections": []}


def test_detection_accuracy_vs_ground_truth(check):
    from collections import Counter
    data = json.loads(DATASET.read_text())
    d = SimulatedDetector()
    hits = sum(Counter((x.label, x.attributes["color"]) for x in d.detect(Frame(f["frame_id"], f["ts"], f["description"])))
               == Counter((o["label"], o["color"]) for o in f["objects"]) for f in data["frames"])
    check("3. Object detection output", ">= 95% of frames match ground truth (label + colour)",
          f"{hits}/{len(data['frames'])} = {hits / len(data['frames']):.1%}")
    assert hits / len(data["frames"]) >= 0.95


# =========================================================================================
# 4. Event extraction
# =========================================================================================

def test_consecutive_detections_become_one_event(check):
    r = Run()
    for ts in ["10:00:00", "10:01:00", "10:02:00"]:
        r.frame(ts, "garage", det("truck", action="stationary", **TRUCK))
    e = r.ctx.events[1]
    actual = {"events": len(r.ctx.events), "frames": e.frame_ids, "activity": e.activity.value}
    check("4. Event extraction", "1 event over frames [1,2,3], activity parked", actual)
    assert actual == {"events": 1, "frames": [1, 2, 3], "activity": "parked"}


def test_event_start_end_duration(check):
    r = Run()
    for ts in ["09:00:00", "09:00:30", "09:02:00"]:
        r.frame(ts, "parking", det("van", "white", "stationary"))
    r.frame("09:03:00", "parking")  # drone still watching, van gone (could be a detector miss)
    r.frame("09:04:00", "parking")  # second empty frame in view: van has left
    e = r.ctx.events[1]
    actual = {"start": e.start_ts, "end": e.end_ts, "duration_s": e.duration_s, "closed": e.close_reason}
    check("4. Event extraction", "start 09:00:00, end 09:02:00, 120 s, closed absent_in_view", actual)
    assert actual == {"start": "09:00:00", "end": "09:02:00", "duration_s": 120, "closed": "absent_in_view"}


def test_entering_leaving_classified_from_observations(check):
    r = Run()
    r.frame("08:00:00", "main_gate", det("car", "red", "entering"))
    r.frame("08:01:00", "main_gate", det("car", "red", "leaving"))
    r.frame("08:05:00", "main_gate", det("van", "white", None))
    actual = [classify_activity(r.ctx.events[i]).value for i in (1, 2)]
    check("4. Event extraction", "car passing_through; van present (no action evidence)", actual)
    assert actual == ["passing_through", "present"]


# =========================================================================================
# 5. Cross-frame context
# =========================================================================================

def test_object_followed_across_zones(check):
    r = Run()
    r.frame("08:03:00", "main_gate", det("truck", action="entering", **TRUCK))
    r.frame("08:04:00", "garage", det("truck", action="stationary", **TRUCK))
    t = r.ctx.tracks[1]
    actual = {"tracks": len(r.ctx.tracks), "zones": t.zones_visited, "first_close": r.ctx.events[1].close_reason}
    check("5. Cross-frame context", "1 track across main_gate -> garage; first event closed by zone_change", actual)
    assert actual == {"tracks": 1, "zones": ["main_gate", "garage"], "first_close": "zone_change"}


def test_two_lookalikes_in_one_frame_are_two_objects(check):
    r = Run()
    r.frame("21:00:00", "parking", det("person", "black", "moving"), det("person", "black", "moving"))
    actual = {"events": len(r.ctx.events), "tracks": len(r.ctx.tracks)}
    check("5. Cross-frame context", "2 events on 2 different tracks (seen at the same time, cannot be one object)", actual)
    assert actual == {"events": 2, "tracks": 2}


def test_unlabelled_sightings_not_linked(check):
    r = Run()
    r.frame("08:00:00", "main_gate", det("person", action="moving"))
    r.frame("12:00:00", "main_gate", det("person", action="moving"))
    actual = len(r.ctx.tracks)
    check("5. Cross-frame context", "2 tracks (no evidence they are the same person)", actual)
    assert actual == 2


def test_context_history_available(check):
    r = Run()
    for ts, act in [("08:00:00", "entering"), ("12:00:00", "leaving"), ("15:00:00", "entering")]:
        r.frame(ts, "main_gate", det("truck", action=act, **TRUCK))
    c = r.ctx.context_for(r.ctx.events[3])
    actual = {"previous_sightings": c["previous_sightings"], "previous_entries": c["previous_entries"]}
    check("5. Cross-frame context", "previous_sightings 2, previous_entries 1", actual)
    assert actual == {"previous_sightings": 2, "previous_entries": 1}


# =========================================================================================
# 6. Repeated vehicle appearances
# =========================================================================================

def test_repeated_vehicle_alert_with_strong_identity(check):
    r = Run()
    for ts in ["08:00:00", "08:01:00"]:
        r.frame(ts, "main_gate" if ts == "08:00:00" else "garage",
                det("truck", action="entering" if ts == "08:00:00" else "stationary", **TRUCK))
    for ts in ["15:00:00", "15:01:00"]:
        r.frame(ts, "main_gate" if ts == "15:00:00" else "parking",
                det("truck", action="entering" if ts == "15:00:00" else "stationary", **TRUCK))
    a = r.alerts("repeated_vehicle")
    actual = [(x.severity.value, x.evidence["entry_count"]) for x in a]
    check("6. Repeated vehicle appearances", "one MEDIUM alert at the 2nd entry", actual)
    assert actual == [("MEDIUM", 2)]


def test_dataset_blue_truck_counts(check, day_db):
    t = next(x for x in day_db.get_tracks(S, "truck") if x["attributes"].get("make") == "Ford")
    actual = {"sightings": t["sightings"], "entries": t["entry_count"], "exits": t["exit_count"]}
    check("6. Repeated vehicle appearances", "blue Ford F150: 9 sightings, 2 entries, 2 exits", actual)
    assert actual == {"sightings": 9, "entries": 2, "exits": 2}


def test_colour_only_repeat_is_low_with_caveat(check):
    r = Run()
    r.frame("08:00:00", "main_gate", det("van", "white", "entering"))
    r.frame("12:00:00", "main_gate", det("van", "white", "entering"))
    r.finish()
    a = r.alerts("repeated_vehicle")
    actual = [(x.severity.value, "different vehicles" in x.explanation) for x in a]
    check("6. Repeated vehicle appearances", "LOW alert that says it may be different vehicles", actual)
    assert actual == [("LOW", True)]


# =========================================================================================
# 7. Nighttime loitering
# =========================================================================================

def test_night_loitering_alert(check):
    r = Run()
    for ts in ["23:30:00", "23:31:00", "23:32:00", "23:33:00"]:
        r.frame(ts, "main_gate", det("person", "black", "stationary"))
    a = r.alerts("night_gate_loitering")
    actual = [(x.severity.value, x.ts, x.evidence["stay_s"]) for x in a]
    check("7. Nighttime loitering", "one HIGH alert at 23:33:00 after 180 s", actual)
    assert actual == [("HIGH", "23:33:00", 180)]


def test_daytime_standing_is_not_night_loitering(check):
    r = Run()
    for ts in ["12:00:00", "12:01:00", "12:02:00", "12:03:00", "12:04:00"]:
        r.frame(ts, "main_gate", det("person", "navy", "stationary"))
    actual = len(r.alerts("night_gate_loitering"))
    check("7. Nighttime loitering", "0 alerts in daytime", actual)
    assert actual == 0


def test_loitering_across_midnight_is_one_event(check):
    r = Run()
    for ts in ["23:58:00", "23:59:00", "00:00:00", "00:01:00"]:
        r.frame(ts, "main_gate", det("person", "black", "stationary"))
    e = r.ctx.events[1]
    actual = {"events": len(r.ctx.events), "activity": e.activity.value, "duration_s": e.duration_s,
              "alerts": len(r.alerts("night_gate_loitering"))}
    check("7. Nighttime loitering", "1 loitering event of 180 s across midnight, 1 alert", actual)
    assert actual == {"events": 1, "activity": "loitering", "duration_s": 180, "alerts": 1}


# =========================================================================================
# 8. Restricted-zone access
# =========================================================================================

@pytest.mark.parametrize("ts, expected", [("15:33:00", "LOW"), ("21:00:00", "HIGH")])
def test_restricted_entry_severity_by_hours(check, ts, expected):
    r = Run()
    r.frame(ts, "restricted_zone", det("person", "yellow", "moving"))
    actual = [x.severity.value for x in r.alerts("restricted_zone_entry")]
    check("8. Restricted-zone access", f"entry at {ts} -> {expected}", actual)
    assert actual == [expected]


def test_restricted_entry_after_loitering_is_critical(check):
    r = Run()
    for ts in ["23:55:00", "23:56:00", "23:57:00", "23:58:00"]:
        r.frame(ts, "main_gate", det("person", "black", "stationary"))
    r.frame("00:02:00", "restricted_zone", det("person", "black", "moving"))
    a = r.alerts("restricted_zone_entry")[0]
    actual = {"severity": a.severity.value, "prior_alerts": a.evidence["prior_alert_ids"], "dt": a.dt}
    check("8. Restricted-zone access", "CRITICAL, linked to loitering alert #1, dated next day", actual)
    assert actual == {"severity": "CRITICAL", "prior_alerts": [1], "dt": "2026-12-10T00:02:00"}


# =========================================================================================
# 9. Drone altitude alerts
# =========================================================================================

@pytest.mark.parametrize("alt, expected", [(45.0, []), (15.0, ["HIGH"]), (130.0, ["HIGH"]), (8.0, ["CRITICAL"])])
def test_altitude_alert_levels(check, alt, expected):
    r = Run()
    r.frame("10:00:00", "garage", altitude=alt)
    actual = [x.severity.value for x in r.alerts("unsafe_altitude")]
    check("9. Drone altitude alerts", f"{alt} m -> {expected or 'no alert'}", actual)
    assert actual == expected


def test_altitude_episode_and_rearm(check):
    r = Run()
    for i, alt in enumerate([15.0, 14.0, 45.0, 12.0]):
        r.frame(f"10:0{i}:00", "garage", altitude=alt)
    actual = [x.evidence["altitude_m"] for x in r.alerts("unsafe_altitude")]
    check("9. Drone altitude alerts", "alerts at 15.0 and 12.0 only (one per unsafe episode)", actual)
    assert actual == [15.0, 12.0]


# =========================================================================================
# 10. Database insertion
# =========================================================================================

def test_full_session_inserted(check, day_db):
    actual = day_db.counts(S)
    check("10. Database insertion", "frames 41, telemetry 41, detections 35, events 25, tracks 13, alerts 5", actual)
    assert actual == {"frames": 41, "telemetry": 41, "detections": 35, "events": 25, "tracks": 13, "alerts": 5}


def test_reinsert_is_idempotent(check, tmp_path):
    with Database(tmp_path / "x.db") as db:
        db.init_schema()
        first, second = run_scenario(DATASET, db), run_scenario(DATASET, db)
    check("10. Database insertion", "same row counts after inserting the session twice", {"first": first, "second": second})
    assert first == second


def test_every_detection_linked_to_event(check, day_db):
    unlinked = day_db.conn.execute("SELECT COUNT(*) FROM detections WHERE session_id=? AND event_id IS NULL",
                                   (S,)).fetchone()[0]
    check("10. Database insertion", "0 detections without an event", unlinked)
    assert unlinked == 0


def test_persistence_after_reopen(check, tmp_path):
    path = tmp_path / "p.db"
    with Database(path) as db:
        db.init_schema()
        run_scenario(DATASET, db)
    with Database(path) as db:
        db.init_schema()
        actual = db.counts(S)["frames"]
    check("10. Database insertion", "41 frames still present after closing and reopening", actual)
    assert actual == 41


# =========================================================================================
# 11. Frame search
# =========================================================================================

def test_search_by_object(check, day_db):
    actual = [f["frame_id"] for f in day_db.frames_by_object("truck", S)]
    check("11. Frame search", "truck frames [6, 7, 11, 14, 16, 17, 25, 37, 38]", actual)
    assert actual == [6, 7, 11, 14, 16, 17, 25, 37, 38]


def test_search_by_location(check, day_db):
    actual = [f["frame_id"] for f in day_db.frames_by_location("restricted_zone", S)]
    check("11. Frame search", "restricted_zone frames [4, 18, 19, 34, 35, 36, 39]", actual)
    assert actual == [4, 18, 19, 34, 35, 36, 39]


def test_search_by_event_and_frame_id(check, day_db):
    actual = {"event_22_frames": [f["frame_id"] for f in day_db.frames_for_event(22, S)],
              "frame_30_events": day_db.get_frame(30, S)["event_ids"]}
    check("11. Frame search", "event 22 -> frames 27..33; frame 30 -> event [22]", actual)
    assert actual == {"event_22_frames": list(range(27, 34)), "frame_30_events": [22]}


def test_search_is_injection_safe(check, day_db):
    actual = {"result": day_db.frames_by_object("x' OR '1'='1", S), "frames_left": day_db.counts(S)["frames"]}
    check("11. Frame search", "no results, table intact (41 frames)", actual)
    assert actual == {"result": [], "frames_left": 41}


# =========================================================================================
# 12. Time-based search
# =========================================================================================

def test_time_range_same_day(check, day_db):
    actual = [f["frame_id"] for f in day_db.frames_between("12:00:00", "12:02:00", S)]
    check("12. Time-based search", "frames [9, 10, 11]", actual)
    assert actual == [9, 10, 11]


def test_time_range_iso(check, day_db):
    actual = [f["dt"] for f in day_db.frames_between("2026-12-09T23:59:00", "2026-12-10T00:01:00", S)]
    check("12. Time-based search", "23:59 (Dec 9), 00:00 and 00:01 (Dec 10)", actual)
    assert actual == ["2026-12-09T23:59:00", "2026-12-10T00:00:00", "2026-12-10T00:01:00"]


def test_time_range_bad_input(check, day_db):
    try:
        day_db.frames_between("noon", "midnight", S)
        actual = "accepted"
    except ValueError:
        actual = "ValueError"
    check("12. Time-based search", "ValueError for non-time input", actual)
    assert actual == "ValueError"


# =========================================================================================
# 13. AI agent retrieval
# =========================================================================================

@pytest.fixture
def agent(day_db):
    return SecurityAgent(day_db, S, llm=LLMClient(api_key=""))


@pytest.mark.parametrize("question, tool, must", [
    ("How many times did the blue truck appear?", "get_object_tracks", ["9 events", "entered 2x"]),
    ("Show all high-priority alerts.", "get_alerts", ["#5 CRITICAL", "#4 CRITICAL", "#3 HIGH"]),
    ("What happened between 23:55 and 00:10?", "search_frames_by_time", ["15 frames"]),
    ("What happened near the main gate?", "get_event_history", ["event 22"]),
])
def test_agent_retrieves_evidence(check, agent, question, tool, must):
    ans = agent.ask(question)
    actual = {"tool": ans.tool_calls[0]["name"] if ans.tool_calls else None,
              "found": [m for m in must if m in ans.answer], "mode": ans.mode}
    check("13. AI agent retrieval", f"{question!r}: tool {tool}, answer contains {must}", actual)
    assert actual["tool"] == tool and actual["found"] == must


def test_agent_single_time_question(check, agent):
    ans = agent.ask("What happened at 23:58?")
    actual = {"tool": ans.tool_calls[0]["name"] if ans.tool_calls else None, "has_frame_30": "frame 30" in ans.answer}
    check("13. AI agent retrieval", "searches a window around 23:58 and returns frame 30", actual)
    assert actual == {"tool": "search_frames_by_time", "has_frame_30": True}


def test_agent_has_no_write_tools(check, agent):
    names = sorted(agent.tools)
    bad = [n for n in names if any(w in n for w in ("create", "raise", "delete", "update", "save", "set"))]
    check("13. AI agent retrieval", "no tools that create/change data", {"tools": names, "write_tools": bad})
    assert bad == []


# =========================================================================================
# 14. Duplicate alert prevention
# =========================================================================================

def test_ongoing_event_one_alert(check):
    r = Run()
    for i in range(10):
        r.frame(f"23:{30 + i}:00", "main_gate", det("person", "black", "stationary"))
    actual = len(r.alerts("night_gate_loitering"))
    check("14. Duplicate alert prevention", "1 loitering alert for a 10-frame stay", actual)
    assert actual == 1


def test_one_trip_two_zones_one_vehicle_alert(check):
    r = Run()
    r.frame("00:05:00", "parking", det("truck", action="moving", **TRUCK))
    r.frame("00:06:00", "main_gate", det("truck", action="leaving", **TRUCK))
    actual = len(r.alerts("night_vehicle_movement"))
    check("14. Duplicate alert prevention", "1 night_vehicle_movement alert for one trip", actual)
    assert actual == 1


def test_repeated_vehicle_alert_once_per_track(check):
    r = Run()
    for h in ["08", "10", "12", "14"]:
        r.frame(f"{h}:00:00", "main_gate", det("truck", action="entering", **TRUCK))
    r.finish()
    actual = len(r.alerts("repeated_vehicle"))
    check("14. Duplicate alert prevention", "1 repeated_vehicle alert for 4 entries", actual)
    assert actual == 1


def test_db_resave_keeps_one_alert_and_status(check, tmp_path):
    with Database(tmp_path / "d.db") as db:
        db.init_schema()
        run_scenario(DATASET, db)
        db.set_alert_status(S, 3, "acknowledged")
        run_scenario(DATASET, db)
        rows = db.alerts(S)
        actual = {"alerts": len(rows), "alert3_status": next(a["status"] for a in rows if a["alert_id"] == 3)}
    check("14. Duplicate alert prevention", "still 5 alerts; alert 3 stays acknowledged", actual)
    assert actual == {"alerts": 5, "alert3_status": "acknowledged"}


# =========================================================================================
# 15. Midnight timestamp handling
# =========================================================================================

def test_session_clock_wraps_once(check):
    ctx = ContextManager()
    actual = [ctx.clock.to_abs(t) for t in ["23:59:50", "00:00:10", "00:00:30"]]
    check("15. Midnight timestamp handling", "[86390, 86410, 86430]", actual)
    assert actual == [86390, 86410, 86430]


def test_clock_range_wraps_past_midnight(check, day_db):
    actual = [f["frame_id"] for f in day_db.frames_between("23:58:00", "00:02:00", S)]
    check("15. Midnight timestamp handling", "frames [30, 31, 32, 33, 34] in real time order", actual)
    assert actual == [30, 31, 32, 33, 34]


def test_dataset_event_dates_cross_midnight(check, day_db):
    e = day_db.event_history(S, activity="loitering")[0]
    actual = {"start": e["start_dt"], "end": e["end_dt"], "duration_s": e["duration_s"]}
    check("15. Midnight timestamp handling", "2026-12-09T23:55:00 -> 2026-12-10T00:01:00, 360 s", actual)
    assert actual == {"start": "2026-12-09T23:55:00", "end": "2026-12-10T00:01:00", "duration_s": 360}


def test_alert_times_ordered_across_midnight(check, day_db):
    dts = [a["dt"] for a in sorted(day_db.alerts(S), key=lambda a: a["abs_s"])]
    check("15. Midnight timestamp handling", "alert datetimes strictly increasing, last ones dated Dec 10", dts)
    assert dts == sorted(dts) and dts[-1].startswith("2026-12-10")


# =========================================================================================
# End-to-end simulated surveillance session
# =========================================================================================

def test_end_to_end_session(check, tmp_path):
    """Fresh DB -> pipeline -> stored index -> searches -> agent questions -> summary -> alert handling."""
    from modules.summary import SessionSummarizer, to_markdown

    steps = {}
    with Database(tmp_path / "e2e.db") as db:
        db.init_schema()
        steps["stored"] = run_scenario(DATASET, db)
        steps["night_frames"] = len(db.frames_between("23:54:00", "00:09:00", S))
        steps["truck_frames"] = len(db.frames_by_object("truck", S))
        steps["active_high"] = [a["alert_id"] for a in db.active_alerts(S, "HIGH")]
        agent = SecurityAgent(db, S, llm=LLMClient(api_key=""))
        transcript = []
        for q in ["What objects were detected?", "How many times did the blue truck appear?",
                  "Were there suspicious activities during nighttime?", "What happened between 23:55 and 00:10?",
                  "Summarize today's surveillance."]:
            a = agent.ask(q)
            transcript.append({"question": q, "mode": a.mode, "tools": [t["name"] for t in a.tool_calls],
                               "answer": a.answer})
        steps["agent_answers"] = sum(bool(t["tools"]) for t in transcript)
        report = SessionSummarizer(db, S, llm=LLMClient(api_key="")).build()
        steps["summary_timeline_items"] = len(report.timeline)
        db.set_alert_status(S, 4, "acknowledged")
        steps["active_high_after_ack"] = [a["alert_id"] for a in db.active_alerts(S, "HIGH")]
        (config.ROOT_DIR / "reports").mkdir(exist_ok=True)
        (config.ROOT_DIR / "reports" / "e2e_session_transcript.md").write_text(
            "# End-to-end session transcript (generated by test_end_to_end_session)\n\n"
            + f"Stored: {json.dumps(steps['stored'])}\n\n"
            + "\n\n".join(f"## Q: {t['question']}\n\n_mode: {t['mode']} · tools: {', '.join(t['tools'])}_\n\n{t['answer']}"
                          for t in transcript)
            + "\n\n---\n\n" + to_markdown(report), encoding="utf-8")
    check("E2E. Simulated surveillance session",
          "41 frames stored; 16 night frames; 9 truck frames; HIGH+ alerts [5,4,3]; 5/5 questions answered from "
          "tools; acknowledging #4 leaves [5,3]", steps)
    assert steps["stored"]["frames"] == 41 and steps["night_frames"] == 16 and steps["truck_frames"] == 9
    assert steps["active_high"] == [5, 4, 3] and steps["agent_answers"] == 5
    assert steps["active_high_after_ack"] == [5, 3] and steps["summary_timeline_items"] > 10
