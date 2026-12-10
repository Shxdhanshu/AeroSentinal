"""SQLite storage and frame index: saves, searches, duplicates, persistence, safety."""
import sqlite3

import pytest

import config
from modules.database import SCHEMA_VERSION, Database
from modules.models import Alert, Detection, Frame, Severity, Telemetry
from modules.pipeline import run_analysis, run_scenario, save_analysis

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"
S = "aerosentinel_day"


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "test.db")
    d.init_schema()
    yield d
    d.close()


@pytest.fixture(scope="module")
def result():
    return run_analysis(DATASET)


@pytest.fixture
def day(db, result):
    save_analysis(db, result)
    return db


def tele(ts, zone):
    return Telemetry(ts=ts, lat=22.25, lon=84.9, altitude=45, speed=0.1, heading=0, battery=90, zone=zone)


def alert(alert_id=1, severity="HIGH", abs_s=100):
    return Alert(alert_id=alert_id, ts="00:01:40", dt=None, category="night_gate_loitering",
                 severity=Severity(severity), location="main_gate", event_id=1, track_id=1, frame_id=1,
                 title="t", explanation="e", recommended_action="r", evidence={"abs_s": abs_s})


# --- Schema & persistence -----------------------------------------------------------------

def test_all_tables_and_indexes_exist(db):
    assert {"sessions", "frames", "telemetry", "detections", "tracks", "events", "event_frames", "alerts",
            "frames_fts"} <= set(db.table_names())
    indexes = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    assert {"idx_frames_ts", "idx_frames_abs", "idx_frames_zone", "idx_det_label", "idx_det_event",
            "idx_events_track", "idx_alerts_status"} <= indexes


def test_index_used_for_object_search(day):
    plan = " ".join(r[3] for r in day.conn.execute(
        "EXPLAIN QUERY PLAN SELECT * FROM detections WHERE session_id = ? AND label = ?", (S, "truck")))
    assert "idx_det_label" in plan


def test_data_survives_restart(tmp_path, result):
    path = tmp_path / "persist.db"
    with Database(path) as first:
        first.init_schema()
        save_analysis(first, result)
        first.set_alert_status(S, 3, "acknowledged")
    with Database(path) as second:
        second.init_schema()  # app restart: schema already current, nothing dropped
        assert second.counts(S)["frames"] == 41
        assert 3 not in [a["alert_id"] for a in second.active_alerts(S)]


def test_outdated_schema_is_rebuilt(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE alerts (id INTEGER PRIMARY KEY, rule_id TEXT, threat_score INTEGER)")
    conn.commit()
    conn.close()
    with Database(path) as d:
        d.init_schema()
        cols = {r[1] for r in d.conn.execute("PRAGMA table_info(alerts)")}
        assert "severity_rank" in cols and "threat_score" not in cols
        assert d.conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION


# --- Saving + duplicate safety ------------------------------------------------------------

def test_save_frame_twice_updates_not_duplicates(db):
    db.save_session("s")
    db.save_frame("s", Frame(1, "10:00:00", "Blue truck at gate"), tele("10:00:00", "main_gate"), 36000)
    db.save_frame("s", Frame(1, "10:00:00", "White van at gate"), tele("10:00:00", "main_gate"), 36000)
    assert db.counts("s")["frames"] == 1 and db.counts("s")["telemetry"] == 1
    assert db.get_frame(1, "s")["description"] == "White van at gate"
    assert db.search_text("truck", "s") == [] and len(db.search_text("van", "s")) == 1


def test_save_detections_replaces_frame_set(db):
    db.save_session("s")
    db.save_frame("s", Frame(1, "10:00:00"), tele("10:00:00", "garage"))
    dets = [Detection(1, "truck", {"color": "blue"}, 0.9, (1, 2, 30, 40)), Detection(1, "person")]
    db.save_detections("s", 1, dets)
    db.save_detections("s", 1, dets)
    rows = db.get_frame(1, "s")["detections"]
    assert len(rows) == 2
    assert (rows[0]["label"], rows[0]["color"], rows[0]["x2"], rows[0]["confidence"]) == ("truck", "blue", 30, 0.9)


def test_save_alert_upsert_keeps_status(db):
    db.save_session("s")
    db.save_alert("s", alert())
    db.set_alert_status("s", 1, "acknowledged")
    db.save_alert("s", alert())  # pipeline re-run
    rows = db.alerts("s")
    assert len(rows) == 1 and rows[0]["status"] == "acknowledged"


def test_rerunning_scenario_is_idempotent(db):
    first = run_scenario(DATASET, db)
    second = run_scenario(DATASET, db)
    assert first == second == {"frames": 41, "telemetry": 41, "detections": 35, "events": 25,
                               "tracks": 13, "alerts": 5}
    links = db.conn.execute("SELECT COUNT(*) FROM event_frames WHERE session_id = ?", (S,)).fetchone()[0]
    assert links == first["detections"]  # every detection belongs to exactly one event
    unlinked = db.conn.execute("SELECT COUNT(*) FROM detections WHERE session_id = ? AND event_id IS NULL", (S,))
    assert unlinked.fetchone()[0] == 0


def test_failed_transaction_rolls_back(db):
    db.save_session("s")
    with pytest.raises(RuntimeError):
        with db.transaction():
            db.save_frame("s", Frame(1, "10:00:00"), tele("10:00:00", "garage"))
            raise RuntimeError("crash mid-save")
    assert db.counts("s")["frames"] == 0


def test_sessions_are_isolated_and_deletable(db, result):
    save_analysis(db, result, "run_a")
    save_analysis(db, result, "run_b")
    assert len(db.frames_by_object("truck", "run_a")) == 9
    assert len(db.frames_by_object("truck")) == 18  # all sessions
    db.delete_session("run_a")
    assert db.counts("run_a")["frames"] == 0 and db.counts("run_b")["frames"] == 41


# --- Frame search -------------------------------------------------------------------------

def test_get_frame_by_id_has_everything(day):
    f = day.get_frame(30, S)
    assert f["ts"] == "23:58:00" and f["zone"] == "main_gate"
    assert f["telemetry"]["altitude"] > 0
    assert [(d["label"], d["color"], d["event_id"]) for d in f["detections"]] == [("person", "black", 22)]
    assert f["event_ids"] == [22]
    assert [a["category"] for a in f["alerts"]] == ["night_gate_loitering"]


def test_get_missing_frame_returns_none(day):
    assert day.get_frame(999, S) is None


def test_frames_by_object(day):
    assert [f["frame_id"] for f in day.frames_by_object("truck", S)] == [6, 7, 11, 14, 16, 17, 25, 37, 38]
    assert [f["frame_id"] for f in day.frames_by_object("VAN", S)] == [9, 10, 13]  # case-insensitive
    assert len(day.frames_by_object("person", S, color="black")) == 10
    assert day.frames_by_object("helicopter", S) == []


def test_frames_by_clock_time(day):
    assert [f["frame_id"] for f in day.frames_between("12:00:00", "12:02:00", S)] == [9, 10, 11]


def test_frames_by_clock_time_across_midnight(day):
    frames = day.frames_between("23:58:00", "00:02:00", S)
    assert [f["frame_id"] for f in frames] == [30, 31, 32, 33, 34]  # ordered by real time, not by text


def test_frames_by_iso_datetime(day):
    frames = day.frames_between("2026-12-09T23:59:00", "2026-12-10T00:01:00", S)
    assert [f["dt"] for f in frames] == ["2026-12-09T23:59:00", "2026-12-10T00:00:00", "2026-12-10T00:01:00"]


def test_bad_time_range_rejected(day):
    with pytest.raises(ValueError):
        day.frames_between("noon", "midnight", S)


def test_frames_by_location(day):
    rows = day.frames_by_location("restricted_zone", S)
    assert [f["frame_id"] for f in rows] == [4, 18, 19, 34, 35, 36, 39]
    assert all(f["zone"] == "restricted_zone" for f in rows)


def test_frames_by_event(day):
    assert [f["frame_id"] for f in day.frames_for_event(22, S)] == list(range(27, 34))
    assert [e["event_id"] for e in day.events_for_frame(21, S)] == [16, 17]


def test_text_search(day):
    assert {f["frame_id"] for f in day.search_text("hoodie fence", S)} == {34, 35}
    assert day.search_text('"; DROP TABLE frames; --', S) == []
    assert day.search_text("", S) == []


# --- Events & alerts ----------------------------------------------------------------------

def test_event_history_for_track(day):
    truck = day.get_tracks(S, label="truck")[0]
    assert truck["entry_count"] == 2 and truck["zones_visited"] == ["main_gate", "garage", "parking"]
    history = day.event_history(S, track_id=truck["track_id"])
    assert len(history) == 9
    assert [h["activity"] for h in history][:2] == ["entering", "parked"]
    assert history == sorted(history, key=lambda h: h["start_abs_s"])


def test_event_history_filters(day):
    loiter = day.event_history(S, activity="loitering")
    assert len(loiter) == 1 and loiter[0]["duration_s"] == 360 and loiter[0]["end_dt"] == "2026-12-10T00:01:00"
    assert {e["zone"] for e in day.event_history(S, zone="garage")} == {"garage"}


def test_active_alerts_sorted_by_severity(day):
    rows = day.active_alerts(S)
    assert [r["severity"] for r in rows] == ["CRITICAL", "CRITICAL", "HIGH", "MEDIUM", "LOW"]
    assert rows[0]["abs_s"] > rows[1]["abs_s"]  # newest first within a severity
    assert [r["severity"] for r in day.active_alerts(S, min_severity="HIGH")] == ["CRITICAL", "CRITICAL", "HIGH"]


def test_acknowledged_alerts_leave_active_list(day):
    assert day.set_alert_status(S, 4, "acknowledged") is True
    assert 4 not in [a["alert_id"] for a in day.active_alerts(S)]
    assert day.set_alert_status(S, 999, "resolved") is False
    with pytest.raises(ValueError):
        day.set_alert_status(S, 1, "ignored")
    with pytest.raises(ValueError):
        day.active_alerts(S, min_severity="EXTREME")


# --- SQL injection safety -----------------------------------------------------------------

@pytest.mark.parametrize("evil", ["truck' OR '1'='1", "x'; DROP TABLE frames; --"])
def test_inputs_are_parameterised(day, evil):
    assert day.frames_by_object(evil, S) == []
    assert day.frames_by_location(evil, S) == []
    assert day.event_history(S, zone=evil) == []
    assert day.counts(S)["frames"] == 41  # tables intact
