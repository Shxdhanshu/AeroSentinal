"""Regression tests for issues found in the senior-engineer review."""
import sqlite3
from pathlib import Path

import cv2
import numpy as np
import pytest
from streamlit.testing.v1 import AppTest

import config
from modules.agent import SecurityAgent
from modules.database import Database
from modules.detection import SimulatedDetector, YoloDetector, iou
from modules.llm_client import LLMClient
from modules.models import Frame
from modules.pipeline import run_scenario, run_video_analysis
from modules.summary import SessionSummarizer

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"
S = "aerosentinel_day"


@pytest.fixture
def day_db(tmp_path):
    db = Database(tmp_path / "r.db")
    db.init_schema()
    run_scenario(DATASET, db)
    yield db
    db.close()


# --- Detection: destinations are not objects in view --------------------------------------

def test_destination_is_not_a_detection():
    det = SimulatedDetector()
    labels = [d.label for d in det.detect(Frame(1, "19:00:00", "Two employees walking to their cars in the parking area"))]
    assert labels == ["person", "person"]
    assert [d.label for d in det.detect(Frame(1, "19:00:00", "Silver car leaving the parking area"))] == ["car"]
    assert [d.label for d in det.detect(Frame(1, "19:00:00", "Guard walking to the car"))] == ["person", "car"]


def test_detection_accuracy_is_now_complete():
    import json
    from collections import Counter
    data = json.loads(DATASET.read_text())
    det = SimulatedDetector()
    misses = [f["frame_id"] for f in data["frames"]
              if Counter((x.label, x.attributes["color"]) for x in det.detect(Frame(f["frame_id"], f["ts"], f["description"])))
              != Counter((o["label"], o["color"]) for o in f["objects"])]
    assert misses == []


# --- Video mode: IoU tracking, fixed zone, day/night, relative paths ----------------------

class Box:
    def __init__(self, cls, conf, xyxy):
        self.cls, self.conf, self.xyxy = np.array([cls]), np.array([conf]), np.array([xyxy], float)


class Result:
    names = {0: "person", 7: "truck"}

    def __init__(self, boxes):
        self.boxes = boxes


class ScriptedModel:
    """Returns one list of boxes per call, in order."""

    def __init__(self, per_frame):
        self.per_frame = list(per_frame)

    def predict(self, image, conf, verbose):
        return [Result(self.per_frame.pop(0) if self.per_frame else [])]


def frame(i):
    return Frame(i, f"12:00:0{i}", source="video", image=np.zeros((200, 200, 3), np.uint8))


def test_iou():
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0
    assert iou(None, (0, 0, 1, 1)) == 0.0


def test_tracker_keeps_id_for_overlapping_boxes():
    model = ScriptedModel([[Box(0, .9, [10, 10, 50, 100])], [Box(0, .9, [14, 12, 54, 102])],
                           [Box(0, .9, [150, 10, 190, 100])], [Box(7, .9, [150, 10, 190, 100])]])
    d = YoloDetector(model=model)
    ids = [d.detect(frame(i))[0].track_id for i in range(4)]
    assert ids[0] == ids[1]  # moved a little: same person
    assert ids[2] != ids[1]  # far away: new object
    assert ids[3] != ids[2]  # different label: new object


@pytest.fixture
def clip(tmp_path):
    path = tmp_path / "clip.mp4"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 2, (200, 200))
    for _ in range(8):
        w.write(np.full((200, 200, 3), 80, np.uint8))
    w.release()
    return path


def test_video_session_uses_one_zone_daytime_and_tracks(clip, tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ROOT_DIR", tmp_path)
    monkeypatch.setattr(config, "VIDEO_FRAMES_DIR", tmp_path / "frames")
    boxes = [[Box(0, .9, [10 + i, 10, 50 + i, 100])] for i in range(4)]
    det = YoloDetector(model=ScriptedModel(boxes))
    r = run_video_analysis(clip, sample_every_s=1.0, detector=det, zone="garage", start_time="14:00:00",
                           start_date="2026-12-09")
    assert {f.telemetry.zone for f in r.frames} == {"garage"}
    assert len(r.context.events) == 1  # one person followed across 4 frames, no zone splits
    e = r.context.events[1]
    assert e.identity_evidence.value == "tracker_id" and e.time_of_day == "day"
    assert r.frames[0].frame.ts == "14:00:00"
    assert r.frames[0].frame.image_path == "frames/clip/frame_000000.jpg"  # relative to project root
    assert r.alerts.alerts == []  # daytime person at a garage: nothing to alert on


def test_video_rejects_unknown_zone(clip):
    with pytest.raises(ValueError):
        run_video_analysis(clip, detector=YoloDetector(model=ScriptedModel([])), zone="moon")


# --- Required outputs: activity log + one-sentence summary --------------------------------

def test_activity_log_matches_assignment_format(day_db):
    r = SessionSummarizer(day_db, S, llm=LLMClient(api_key="")).build()
    lines = [i["line"] for i in r.activity_log]
    assert "Blue Ford F150 truck parked at garage, 08:04." in lines
    assert "ALERT HIGH: Person loitering at main gate at night, 23:58." in lines
    assert "Person in black clothing loitering at main gate, 23:55-00:01." in lines
    dts = [i["dt"] for i in r.activity_log]
    assert dts == sorted(dts)  # chronological across midnight
    assert len(lines) == len(day_db.event_history(S)) + len(day_db.alerts(S))  # per event, not per frame


def test_one_sentence_summary(day_db):
    r = SessionSummarizer(day_db, S, llm=LLMClient(api_key="")).build()
    s = r.one_liner
    assert s.endswith(".") and s.count(". ") == 0 and len(s.split()) <= 45
    assert "5 drone missions" in s and "blue Ford F150 truck entered 2 times" in s and "5 alerts (2 critical)" in s


def test_llm_one_liner_rejected_when_invented(day_db):
    class Fake:
        available = True

        def why_unavailable(self):
            return None

        def complete(self, prompt, system=None):
            return "A burglar broke in at 02:30 and stole 7 bikes."

    r = SessionSummarizer(day_db, S, llm=Fake()).build()
    assert r.one_liner_mode == "deterministic" and any("rejected" in w for w in r.warnings)


# --- Agent: follow-ups, event queries, limits, tool errors --------------------------------

@pytest.fixture
def agent(day_db):
    return SecurityAgent(day_db, S, llm=LLMClient(api_key=""))


def test_follow_up_uses_previous_object(agent):
    agent.ask("How many times did the blue truck appear?")
    r = agent.ask("When did it last leave?")
    assert r.tool_calls[0] == {"name": "get_object_tracks", "args": {"object_type": "truck", "color": "blue"}}
    assert "00:06:00" in r.answer and any("Follow-up" in w for w in r.warnings)


def test_show_object_events(agent):
    r = agent.ask("Show all truck events")
    assert r.tool_calls[0]["name"] == "get_event_history" and "9 truck events" in r.answer


def test_long_question_rejected(agent):
    r = agent.ask("x" * 600)
    assert r.tool_calls == [] and "500 characters" in r.answer


def test_tool_database_error_is_contained(agent, monkeypatch):
    def boom(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(agent.db, "get_tracks", boom)
    out = agent.run_tool("get_object_tracks", {"object_type": "truck"})
    assert out == {"error": "get_object_tracks failed: OperationalError"}


def test_summary_tool_has_no_per_frame_queries(agent, monkeypatch):
    calls = []
    original = agent.db.get_frame
    monkeypatch.setattr(agent.db, "get_frame", lambda *a, **k: calls.append(1) or original(*a, **k))
    s = agent.get_monitoring_summary()
    assert calls == [] and s["empty_frames"] == 10


# --- Dashboard: auto-load, error boundary, safe files -------------------------------------

def test_fresh_deploy_autoloads_sample(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "fresh.db")
    at = AppTest.from_file(str(config.ROOT_DIR / "app.py"), default_timeout=90).run()
    assert not at.exception
    with Database(tmp_path / "fresh.db") as db:
        assert db.counts(S)["frames"] == 41
        assert db.counts("video_sample_property")["detections"] == 13  # recorded YOLO run, no torch needed
    assert at.selectbox(key="session_id").value == S  # reviewers land on the simulated day
    assert "5 drone missions" in " ".join(m.value for m in at.markdown)


def test_recorded_video_replay_matches_live_yolo_run():
    """The cloud demo replays saved YOLO detections; context and alerts must come out as in the live run."""
    import json

    from modules.pipeline import replay_video_sample

    path = config.DATA_DIR / "samples" / "video_sample.json"
    result = replay_video_sample(path)
    assert result.name == "video_sample_property" and result.source == "video"
    assert len(result.frames) == 8 and sum(len(r.detections) for r in result.frames) == 13
    assert len(result.context.events) == 6 and len(result.alerts.alerts) == 0  # report Table: 6 events with tracker
    for r in result.frames:  # frame images ship with the repo and are stored as relative paths
        assert not Path(r.frame.image_path).is_absolute() and (config.ROOT_DIR / r.frame.image_path).exists()
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert all(d["track_id"] is not None for f in raw["frames"] for d in f["detections"])


def test_page_error_is_contained(day_db, monkeypatch):
    from dashboard import pages

    monkeypatch.setattr(config, "DB_PATH", day_db.db_path)

    def broken():
        raise RuntimeError("boom")

    monkeypatch.setattr(pages, "overview_page", broken)
    at = AppTest.from_file(str(config.ROOT_DIR / "app.py"), default_timeout=60).run()
    assert not at.exception
    assert "unexpected error (RuntimeError)" in at.error[0].value and "boom" not in at.error[0].value


def test_show_image_refuses_files_outside_project(tmp_path):
    from dashboard.ui import show_image

    outside = tmp_path / "secret.jpg"
    cv2.imwrite(str(outside), np.zeros((4, 4, 3), np.uint8))
    assert show_image(str(outside)) is False
    assert show_image("../../etc/passwd") is False


def test_upload_saved_with_safe_name(tmp_path, monkeypatch):
    from dashboard.pages import _save_upload

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)

    class Upload:
        def __init__(self, name, data=b"fake video bytes"):
            self.name, self._data = name, data

        def getvalue(self):
            return self._data

    saved = _save_upload(Upload("../../../evil name!.mp4"))
    assert saved.parent == tmp_path / "videos" and saved.suffix == ".mp4"
    assert ".." not in saved.name and " " not in saved.name and "!" not in saved.name
    assert _save_upload(Upload("payload.exe")) is None


# =========================================================================================
# Second review pass
# =========================================================================================

from modules.alerts import AlertEngine  # noqa: E402
from modules.context import ContextManager  # noqa: E402
from modules.models import Detection, Telemetry  # noqa: E402
from modules.pipeline import inject_frame  # noqa: E402


def _det(label, color=None, action=None, **extra):
    return Detection(frame_id=0, label=label, attributes={"color": color, "action": action, **extra})


class Sim:
    def __init__(self, **ctx_kw):
        self.ctx, self.eng, self.i = ContextManager("2026-12-09", **ctx_kw), AlertEngine(session_date="2026-12-09"), 0

    def frame(self, ts, zone, *dets):
        self.i += 1
        t = Telemetry(ts, 22.25, 84.9, 45.0, 0.1, 0.0, 90.0, zone)
        update = self.ctx.process_frame(Frame(self.i, ts), t, list(dets))
        self.eng.evaluate(self.i, ts, self.ctx.clock.last, t, update, self.ctx)
        return update

    def alerts(self, category):
        return [a for a in self.eng.alerts if a.category == category]


def test_single_missed_detection_does_not_split_loitering():
    s = Sim()
    p = lambda: _det("person", "black", "stationary")  # noqa: E731
    for ts, dets in [("23:30:00", [p()]), ("23:31:00", [p()]), ("23:32:00", []),  # detector misses one frame
                     ("23:33:00", [p()]), ("23:34:00", [p()]), ("23:35:00", [p()])]:
        s.frame(ts, "main_gate", *dets)
    assert len(s.ctx.events) == 1 and s.ctx.events[1].duration_s == 300
    assert [a.ts for a in s.alerts("night_gate_loitering")] == ["23:33:00"]


def test_two_missed_frames_in_view_close_the_event():
    s = Sim()
    s.frame("10:00:00", "garage", _det("van", "white", "stationary"))
    s.frame("10:01:00", "garage")
    s.frame("10:02:00", "garage")
    assert s.ctx.events[1].close_reason == "absent_in_view" and s.ctx.events[1].end_ts == "10:00:00"


def test_restricted_reentry_not_duplicated():
    s = Sim()
    for ts, dets in [("21:00:00", [_det("person", "red", "moving")]), ("21:01:00", []), ("21:02:00", []),
                     ("21:03:00", [_det("person", "red", "moving")]), ("21:04:00", []), ("21:05:00", []),
                     ("21:06:00", [_det("person", "red", "moving")])]:
        s.frame(ts, "restricted_zone", *dets)
    assert len(s.ctx.events) == 3  # three separate entries are still recorded as events
    assert [(a.ts, a.severity.value) for a in s.alerts("restricted_zone_entry")] == [("21:00:00", "HIGH")]


def test_reentry_after_window_alerts_again():
    s = Sim()
    s.frame("21:00:00", "restricted_zone", _det("person", "red", "moving"))
    s.frame("21:01:00", "restricted_zone")
    s.frame("21:02:00", "restricted_zone")
    s.frame("21:20:00", "restricted_zone", _det("person", "red", "moving"))  # 20 min later
    assert len(s.alerts("restricted_zone_entry")) == 2


def test_unidentified_reentry_deduplicated_by_label_and_place():
    s = Sim()
    for ts, dets in [("22:00:00", [_det("person", None, "moving")]), ("22:01:00", []), ("22:02:00", []),
                     ("22:03:00", [_det("person", None, "moving")])]:
        s.frame(ts, "restricted_zone", *dets)
    assert len(s.ctx.tracks) == 2 and len(s.alerts("restricted_zone_entry")) == 1


def test_escalation_is_not_suppressed_as_duplicate():
    s = Sim()
    s.frame("23:50:00", "restricted_zone", _det("person", "black", "moving"))  # HIGH (after hours)
    s.frame("23:51:00", "restricted_zone")
    s.frame("23:52:00", "restricted_zone")
    for ts in ["23:53:00", "23:54:00", "23:55:00", "23:56:00"]:
        s.frame(ts, "main_gate", _det("person", "black", "stationary"))  # loiters -> HIGH loitering alert
    s.frame("23:57:00", "restricted_zone", _det("person", "black", "moving"))  # back in: now CRITICAL
    assert [a.severity.value for a in s.alerts("restricted_zone_entry")] == ["HIGH", "CRITICAL"]


def test_vehicle_in_restricted_zone_alerts():
    s = Sim()
    s.frame("22:00:00", "restricted_zone", _det("truck", "white", "stationary"))
    a = s.alerts("restricted_zone_entry")
    assert [(x.severity.value, x.title) for x in a] == [("HIGH", "Truck in restricted zone")]
    assert "vehicle" in a[0].recommended_action


def test_telemetry_half_range_rejected(day_db):
    with pytest.raises(ValueError):
        day_db.telemetry(S, start="23:55:00")


# --- Live frame injection -----------------------------------------------------------------

def test_inject_frame_runs_full_pipeline(day_db):
    r = inject_frame(day_db, S, "White truck parked inside the restricted zone", "restricted_zone", "00:25:00",
                     altitude=12)
    assert r["session_id"] == f"{S}_live" and r["frame_id"] == 42
    assert r["detections"][0]["label"] == "truck"
    assert sorted(a["category"] for a in r["new_alerts"]) == ["restricted_zone_entry", "unsafe_altitude"]
    assert day_db.counts(S)["frames"] == 41 and day_db.counts(f"{S}_live")["frames"] == 42  # original untouched
    f = day_db.get_frame(42, f"{S}_live")
    assert f["zone"] == "restricted_zone" and f["telemetry"]["altitude"] == 12.0


def test_inject_uses_context_from_earlier_frames(day_db):
    r = inject_frame(day_db, S, "Blue Ford F150 entering through the main gate", "main_gate", "00:30:00")
    truck = next(t for t in day_db.get_tracks(f"{S}_live", "truck") if t["attributes"].get("make") == "Ford")
    assert truck["entry_count"] == 3 and truck["sightings"] == 10  # linked to the 9 earlier sightings
    # 00:30 is night, 25 min after the last vehicle alert: a new night-movement alert is correct, but the
    # truck already has its repeated-vehicle alert, so that one must not be raised again
    assert [a["category"] for a in r["new_alerts"]] == ["night_vehicle_movement"]


def test_inject_chain_and_rebuild_leave_no_stale_rows(day_db):
    inject_frame(day_db, S, "White truck parked inside the restricted zone", "restricted_zone", "00:25:00")
    inject_frame(day_db, f"{S}_live", "Restricted zone clear", "restricted_zone", "00:26:00")
    assert day_db.counts(f"{S}_live")["frames"] == 43
    inject_frame(day_db, S, "Parking area quiet", "parking", "00:12:00")  # rebuild from the original
    c = day_db.counts(f"{S}_live")
    assert c["frames"] == 42 and c["alerts"] == 5
    assert not [a for a in day_db.alerts(f"{S}_live") if "Truck" in a["title"]]


@pytest.mark.parametrize("args, message", [
    (("", "main_gate", "00:20:00"), "Describe"),
    (("x" * 301, "main_gate", "00:20:00"), "under 300"),
    (("Person at gate", "moon", "00:20:00"), "Unknown zone"),
    (("Person at gate", "main_gate", "00:05:00"), "earlier than the previous frame"),
    (("Person at gate", "main_gate", "25:00:00"), "HH:MM:SS"),
    (("White truck inside the restricted zone", "main_gate", "00:20:00"), "mentions restricted zone"),
])
def test_inject_validation(day_db, args, message):
    with pytest.raises(ValueError, match=message):
        inject_frame(day_db, S, *args)


def test_inject_rejected_for_video_sessions(day_db):
    day_db.save_session("video_clip", source="video")
    with pytest.raises(ValueError, match="simulated"):
        inject_frame(day_db, "video_clip", "Person at gate", "main_gate")


# --- Dashboard buttons that switch session (previously crashed) ---------------------------

def _app(db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", db_path)
    return AppTest.from_file(str(config.ROOT_DIR / "app.py"), default_timeout=90)


def test_reload_sample_button_works(day_db, monkeypatch):
    at = _app(day_db.db_path, monkeypatch).run()
    next(b for b in at.button if b.label == "Reload sample data").click().run()
    assert not at.exception and at.selectbox(key="session_id").value == S


def test_inject_form_in_dashboard(day_db):
    from tests.test_dashboard import TEMPLATE

    page = AppTest.from_string(TEMPLATE.format(db=day_db.db_path, sid=S, page="live_page"), default_timeout=90).run()
    form_text = next(t for t in page.text_input if t.label == "What does the camera see?")
    form_text.set_value("White truck parked inside the restricted zone")
    next(sb for sb in page.selectbox if sb.label == "Location").select("restricted_zone")
    next(t for t in page.text_input if t.label == "Time (HH:MM:SS)").set_value("00:25")
    next(b for b in page.button if b.label == "Process frame").click().run()
    assert not page.exception
    assert page.session_state.pending_session == f"{S}_live"
    with Database(day_db.db_path) as db:
        assert db.counts(f"{S}_live")["frames"] == 42


def test_assistant_rate_limit(day_db, monkeypatch):
    from modules import llm_client
    from tests.test_dashboard import TEMPLATE

    # pretend an LLM key is configured (the limit protects paid API calls); restored automatically afterwards
    monkeypatch.setattr(llm_client.LLMClient, "available", property(lambda self: True))
    monkeypatch.setattr(llm_client.LLMClient, "chat",
                        lambda self, *a, **k: (_ for _ in ()).throw(llm_client.LLMError("offline")))
    monkeypatch.setattr(config, "ASSISTANT_MAX_PER_MINUTE", 1)
    script = TEMPLATE.format(db=day_db.db_path, sid=S, page="assistant_page")
    at = AppTest.from_string(script, default_timeout=60).run()
    at.chat_input[0].set_value("What objects were detected?").run()
    at.chat_input[0].set_value("Show all high-priority alerts.").run()
    assert any("1 AI questions per minute" in w.value for w in at.warning)
    assert len(at.session_state[f"chat::{S}"]) == 2  # only the first question was answered
