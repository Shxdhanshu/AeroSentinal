"""Collect every number quoted in the technical report, from real runs in this environment.

    python tests/report_metrics.py   ->  reports/report_metrics.json (+ figures data)

Nothing here is estimated: each value is computed by running the application code.
"""
from __future__ import annotations

import json
import logging
import platform
import statistics
import time
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
logging.disable(logging.WARNING)

import config  # noqa: E402
from modules.alerts import AlertEngine  # noqa: E402
from modules.context import ContextManager  # noqa: E402
from modules.database import Database  # noqa: E402
from modules.detection import SimulatedDetector, YoloDetector  # noqa: E402
from modules.models import Detection, Frame, Telemetry  # noqa: E402
from modules.pipeline import run_analysis, run_scenario, run_video_analysis, save_analysis  # noqa: E402

ROOT = config.ROOT_DIR
OUT = ROOT / "reports" / "report_metrics.json"
DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"
M: dict = {"environment": {"python": platform.python_version(), "os": f"{platform.system()} {platform.release()}",
                           "cpu": platform.processor() or platform.machine()}}


def timeit(fn, repeat=5):
    times = []
    for _ in range(repeat):
        t = time.perf_counter()
        out = fn()
        times.append(time.perf_counter() - t)
    return out, statistics.median(times)


# --- tests (from the JUnit file written by tests/audit_report.py) ---------------------------
def junit(path):
    root = ET.parse(path).getroot()
    rows = []
    for tc in root.iter("testcase"):
        status = ("FAIL" if tc.find("failure") is not None else "ERROR" if tc.find("error") is not None
                  else "SKIPPED" if tc.find("skipped") is not None else "PASS")
        props = {p.get("name"): p.get("value") for p in tc.iter("property")}
        rows.append({"file": tc.get("classname", "").split(".")[-1], "name": tc.get("name"), "status": status,
                     "time": float(tc.get("time") or 0), **props})
    return rows


after = junit(ROOT / "reports" / "junit.xml")
before = junit(ROOT / "reports" / "junit_before_fixes.xml")
by_file = Counter(r["file"] for r in after)
M["tests"] = {
    "total": len(after), "status": dict(Counter(r["status"] for r in after)),
    "duration_s": round(sum(r["time"] for r in after), 1),
    "by_file": dict(sorted(by_file.items(), key=lambda x: -x[1])),
    "audit_categories": dict(Counter(r["category"] for r in after if r.get("category"))),
    "audit_rows": [{k: r.get(k) for k in ("category", "name", "expected", "actual", "status")}
                   for r in after if r.get("category")],
    "before_fixes": {"total": len(before), "status": dict(Counter(r["status"] for r in before)),
                     "failed": [{"name": r["name"], "actual": r.get("actual")} for r in before if r["status"] != "PASS"]},
}

# --- dataset ---------------------------------------------------------------------------------
data = json.loads(DATASET.read_text())
frames = data["frames"]
M["dataset"] = {
    "frames": len(frames), "missions": len({f["mission_id"] for f in frames}),
    "first": frames[0]["datetime"], "last": frames[-1]["datetime"],
    "night_frames": sum(f["time_of_day"] == "night" for f in frames),
    "empty_frames": sum(not f["objects"] for f in frames),
    "objects_by_label": dict(Counter(o["label"] for f in frames for o in f["objects"])),
    "tags": dict(Counter(t for f in frames for t in f["tags"])),
    "zones": dict(Counter(f["location"] for f in frames)),
}

# --- simulated detection accuracy vs hand-written ground truth --------------------------------
det = SimulatedDetector()
exact = labels_ok = 0
obj_tp = obj_fp = obj_fn = 0
act_total = act_ok = 0
for f in frames:
    got = det.detect(Frame(f["frame_id"], f["ts"], f["description"]))
    g = Counter((d.label, d.attributes["color"]) for d in got)
    t = Counter((o["label"], o["color"]) for o in f["objects"])
    exact += g == t
    labels_ok += Counter(d.label for d in got) == Counter(o["label"] for o in f["objects"])
    obj_tp += sum((g & t).values())
    obj_fp += sum((g - t).values())
    obj_fn += sum((t - g).values())
M["simulated_detection"] = {"frames": len(frames), "exact_frames": exact, "label_count_frames": labels_ok,
                            "objects_tp": obj_tp, "objects_fp": obj_fp, "objects_fn": obj_fn}

# --- pipeline on the sample day --------------------------------------------------------------
res = run_analysis(DATASET)
ctx, eng = res.context, res.alerts
M["day"] = {
    "detections": sum(len(r.detections) for r in res.frames), "events": len(ctx.events), "tracks": len(ctx.tracks),
    "events_by_activity": dict(Counter(e.activity.value for e in ctx.events.values())),
    "evidence": dict(Counter(t.identity_evidence.value for t in ctx.tracks.values())),
    "alerts": [{k: a.to_dict()[k] for k in ("alert_id", "ts", "dt", "severity", "category", "location", "title",
                                              "explanation", "recommended_action")} for a in eng.alerts],
    "loitering": [{"start": e.start_dt, "end": e.end_dt, "duration_s": e.duration_s, "frames": e.frame_ids}
                  for e in ctx.events.values() if e.activity.value == "loitering"],
    "truck": next({"sightings": len(t.event_ids), "entries": t.entry_count, "exits": t.exit_count,
                   "zones": t.zones_visited} for t in ctx.tracks.values() if t.attributes.get("make") == "Ford"),
}


# --- experiments: behaviour with and without the fixes ---------------------------------------
def simulate(seq, absent_frames, window):
    old = config.ALERT_REPEAT_WINDOW_S
    config.ALERT_REPEAT_WINDOW_S = window
    try:
        c, e = ContextManager("2026-12-09", absent_frames=absent_frames), AlertEngine(session_date="2026-12-09")
        for i, (ts, zone, dets) in enumerate(seq, 1):
            tl = Telemetry(ts, 22.25, 84.9, 45.0, 0.1, 0.0, 90.0, zone)
            update = c.process_frame(Frame(i, ts), tl, dets)
            e.evaluate(i, ts, c.clock.last, tl, update, c)
        return c, e
    finally:
        config.ALERT_REPEAT_WINDOW_S = old


def person(color="black", action="stationary"):
    return Detection(0, "person", {"color": color, "action": action})


dropout = [("23:30:00", "main_gate", [person()]), ("23:31:00", "main_gate", [person()]),
           ("23:32:00", "main_gate", []), ("23:33:00", "main_gate", [person()]),
           ("23:34:00", "main_gate", [person()]), ("23:35:00", "main_gate", [person()])]
reentry = [("21:00:00", "restricted_zone", [person("red", "moving")]), ("21:01:00", "restricted_zone", []),
           ("21:02:00", "restricted_zone", []), ("21:03:00", "restricted_zone", [person("red", "moving")]),
           ("21:04:00", "restricted_zone", []), ("21:05:00", "restricted_zone", []),
           ("21:06:00", "restricted_zone", [person("red", "moving")])]
exp = {}
for label, absent in (("close_after_1_missed_frame", 1), ("close_after_2_missed_frames", 2)):
    c, e = simulate(dropout, absent, config.ALERT_REPEAT_WINDOW_S)
    exp.setdefault("dropout", {})[label] = {
        "events": len(c.events), "loitering_alerts": sum(a.category == "night_gate_loitering" for a in e.alerts)}
for label, window in (("no_repeat_window", 0), ("repeat_window_600s", 600)):
    c, e = simulate(reentry, 2, window)
    exp.setdefault("reentry", {})[label] = {
        "events": len(c.events), "restricted_alerts": sum(a.category == "restricted_zone_entry" for a in e.alerts)}
M["experiments"] = exp

# --- real video: YOLO on the sample clip, with and without frame-to-frame tracking ------------
video = config.DATA_DIR / "videos" / "sample_property.mp4"
try:
    import cv2
    cap = cv2.VideoCapture(str(video))
    vinfo = {"fps": cap.get(cv2.CAP_PROP_FPS), "frames": int(cap.get(cv2.CAP_PROP_FRAME_COUNT)),
             "width": int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), "height": int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))}
    cap.release()
    yolo = YoloDetector()
    t0 = time.perf_counter()
    vr = run_video_analysis(video, sample_every_s=1.0, detector=yolo, start_date="2026-12-09")
    v_time = time.perf_counter() - t0
    dets = [d for r in vr.frames for d in r.detections]
    per_frame = [{"frame": r.frame.frame_id, "t": r.frame.video_time_s,
                  "objects": [(d.label, round(d.confidence, 2), d.track_id) for d in r.detections]}
                 for r in vr.frames]

    class NoTracking(YoloDetector):
        def _assign_tracks(self, found):  # ablation: colour-only identity, as before the fix
            return None

    vr_nt = run_video_analysis(video, sample_every_s=1.0, detector=NoTracking(), start_date="2026-12-09")
    vid_db = Database(":memory:")
    vid_db.init_schema()
    save_analysis(vid_db, vr)
    M["video"] = {
        "file": video.name, **vinfo, "sampled_frames": len(vr.frames), "detections": len(dets),
        "by_label": dict(Counter(d.label for d in dets)),
        "confidence": {"min": round(min(d.confidence for d in dets), 3), "median": round(statistics.median(
            d.confidence for d in dets), 3), "max": round(max(d.confidence for d in dets), 3)},
        "empty_frames": sum(not r.detections for r in vr.frames),
        "with_tracking": {"events": len(vr.context.events), "tracks": len(vr.context.tracks)},
        "without_tracking": {"events": len(vr_nt.context.events), "tracks": len(vr_nt.context.tracks),
                             "colours_seen_for_people": sorted({d.attributes.get("color") for r in vr_nt.frames
                                                                 for d in r.detections if d.label == "person"})},
        "alerts": len(vr.alerts.alerts), "processing_s": round(v_time, 2), "per_frame": per_frame,
        "frames_with_images": [r.frame.image_path for r in vr.frames if r.detections][:1],
    }
except Exception as exc:  # recorded, never invented
    M["video"] = {"error": f"{exc.__class__.__name__}: {exc}"}

# --- performance -------------------------------------------------------------------------------
perf = {}
_, perf["pipeline_41_frames_s"] = timeit(lambda: run_analysis(DATASET))
big = {"name": "big", "start_date": "2026-12-09", "frames": []}
from modules.telemetry import TelemetryConfig, TelemetrySimulator  # noqa: E402
from dataclasses import asdict  # noqa: E402
import copy  # noqa: E402
for n in (1000, 5000):
    sim = TelemetrySimulator(TelemetryConfig(seed=1, num_records=n, interval_s=15, start_time="00:00:00"))
    ts = sim.default_timestamps()
    fr = []
    for i, t in enumerate(ts):
        f = copy.deepcopy(frames[i % len(frames)])
        f["frame_id"], f["ts"] = i + 1, t
        fr.append(f)
    tele = sim.for_frames([Frame(f["frame_id"], f["ts"]) for f in fr], zones=[f["location"] for f in fr])
    for f in fr:
        d = asdict(tele[f["frame_id"]])
        d.pop("frame_id")
        f["telemetry"] = d
    path = Path(f"/tmp/aerosentinel_big_{n}.json")
    path.write_text(json.dumps({"name": f"big{n}", "start_date": "2026-12-09", "frames": fr}))
    with Database(":memory:") as db:
        db.init_schema()
        t = time.perf_counter()
        counts = run_scenario(path, db)
        perf[f"pipeline_and_store_{n}_frames_s"] = round(time.perf_counter() - t, 3)
        perf[f"rows_{n}"] = counts
        sid = f"big{n}"
        for name, fn in (("frames_by_object", lambda: db.frames_by_object("truck", sid)),
                         ("time_range", lambda: db.frames_between("01:00:00", "02:00:00", sid)),
                         ("text", lambda: db.search_text("hoodie fence", sid)),
                         ("active_alerts", lambda: db.active_alerts(sid, "HIGH"))):
            rows, seconds = timeit(fn)
            perf[f"query_{name}_{n}_ms"] = round(seconds * 1000, 2)
            perf[f"query_{name}_{n}_rows"] = len(rows)

# dashboard page render (server side, Streamlit AppTest) on the sample day
try:
    from streamlit.testing.v1 import AppTest
    tpl = (ROOT / "tests" / "test_dashboard.py").read_text().split('TEMPLATE = """')[1].split('"""')[0]
    with Database("/tmp/report_day.db") as db:
        db.init_schema()
        run_scenario(DATASET, db)
    pages = {}
    for page in ["overview_page", "live_page", "timeline_page", "alerts_page", "explorer_page", "assistant_page"]:
        at = AppTest.from_string(tpl.format(db="/tmp/report_day.db", sid="aerosentinel_day", page=page), default_timeout=120)
        at.run()
        samples = []
        for _ in range(3):
            t = time.perf_counter()
            at.run()
            samples.append(time.perf_counter() - t)
        pages[page.replace("_page", "")] = round(statistics.median(samples), 3)
    perf["page_render_41_frames_s"] = pages
except Exception as exc:
    perf["page_render_error"] = str(exc)
perf["pipeline_41_frames_s"] = round(perf["pipeline_41_frames_s"], 4)
M["performance"] = perf

OUT.write_text(json.dumps(M, indent=2, default=str))
print(f"Wrote {OUT}")
print(json.dumps({k: M[k] for k in ("simulated_detection", "experiments", "performance")}, indent=1, default=str))
print(json.dumps({k: v for k, v in M["video"].items() if k != "per_frame"}, indent=1, default=str))
