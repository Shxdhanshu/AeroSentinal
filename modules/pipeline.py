"""Runs the modules frame by frame: source -> detect -> context/events -> alerts (-> DB, later)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from modules.alerts import AlertEngine
from modules.context import ContextManager
from modules.database import Database
from modules.detection import Detector, SimulatedDetector
from modules.logger import get_logger
from modules.models import Detection, Frame, Telemetry

log = get_logger(__name__)


@dataclass
class FrameRecord:
    frame: Frame
    telemetry: Telemetry | None
    detections: list[Detection]
    abs_s: int
    dt: str | None


@dataclass
class AnalysisResult:
    name: str
    context: ContextManager
    alerts: AlertEngine
    frames: list[FrameRecord] = field(default_factory=list)
    source: str = "simulated"
    start_date: str | None = None


def run_analysis(scenario_path: Path, detector: Detector | None = None,
                 rules: dict | None = None) -> AnalysisResult:
    """Simulated mode: detection + context + alerts over a scenario file that carries its own telemetry."""
    data = json.loads(Path(scenario_path).read_text(encoding="utf-8"))
    detector = detector or SimulatedDetector()
    ctx = ContextManager(session_date=data.get("start_date"))
    engine = AlertEngine(rules=rules, session_date=data.get("start_date"))
    records: list[FrameRecord] = []
    for raw in data["frames"]:
        frame = Frame(frame_id=raw["frame_id"], ts=raw["ts"], description=raw["description"])
        telemetry = Telemetry(**raw["telemetry"], frame_id=raw["frame_id"]) if "telemetry" in raw else None
        detections = detector.detect(frame)
        update = ctx.process_frame(frame, telemetry, detections)
        engine.evaluate(frame.frame_id, frame.ts, ctx.clock.last, telemetry, update, ctx)
        records.append(FrameRecord(frame, telemetry, detections, ctx.clock.last, ctx._iso(ctx.clock.last)))
    last = data["frames"][-1] if data["frames"] else {"frame_id": None, "ts": "00:00:00"}
    engine.evaluate(last["frame_id"], last["ts"], ctx.clock.last or 0, None,
                    {"closed": ctx.finalize()}, ctx)
    log.info("Scenario %s: %d events, %s", data.get("name"), len(ctx.events), engine.summary())
    return AnalysisResult(data.get("name", Path(scenario_path).stem), ctx, engine, records,
                          detector.mode, data.get("start_date"))


def relative_to_root(path: str | None) -> str | None:
    """Store project paths relative to the project root so the database survives moving/deploying."""
    import config

    if not path:
        return path
    try:
        return Path(path).resolve().relative_to(config.ROOT_DIR).as_posix()
    except ValueError:
        return path


def describe_detections(detections: list[Detection]) -> str:
    """Searchable text for a real video frame, built only from what YOLO reported."""
    if not detections:
        return "No objects detected"
    counts: dict[str, int] = {}
    for d in detections:
        counts[d.label] = counts.get(d.label, 0) + 1
    return "Detected: " + ", ".join(f"{n} {label}" for label, n in counts.items()) + " (YOLO)"


def run_video_analysis(video_path: Path | str, sample_every_s: float | None = None,
                       start_date: str | None = None, detector: Detector | None = None,
                       rules: dict | None = None, zone: str | None = None,
                       start_time: str | None = None, frames: list[Frame] | None = None) -> AnalysisResult:
    """Video mode: OpenCV frames -> YOLO (+IoU tracking) -> hovering telemetry over one zone -> context -> alerts.

    A recorded clip is a fixed view, so the drone is simulated hovering over `zone` for the whole clip
    (a patrol route would split one continuous scene into fake zone changes). `start_time` is the clock
    time of the first frame, which decides day/night rules.
    """
    import config
    from datetime import date

    from modules.detection import YoloDetector
    from modules.telemetry import TelemetrySimulator

    video_path = Path(video_path)
    start_date = start_date or date.today().isoformat()
    zone = zone or config.VIDEO_ZONE
    if zone not in config.ZONES:
        raise ValueError(f"Unknown zone {zone!r}; use one of {config.ZONES}")
    if frames is None:  # `frames` is passed when replaying a recorded sample (no video decoding needed)
        from modules.video_processor import OpenCVVideoSource

        source = OpenCVVideoSource(video_path, sample_every_s=sample_every_s or config.FRAME_SAMPLE_EVERY_S,
                                   start_time=start_time or config.VIDEO_START_TIME,
                                   save_dir=config.VIDEO_FRAMES_DIR / video_path.stem)
        frames = list(source.frames())
    detector = detector or YoloDetector()
    if not frames:
        raise ValueError(f"No frames could be read from {video_path.name}")
    telemetry = TelemetrySimulator().for_frames(frames, zones=[zone] * len(frames))
    ctx = ContextManager(session_date=start_date, absent_frames=max(config.EVENT_ABSENT_FRAMES, 3))
    engine = AlertEngine(rules=rules, session_date=start_date)
    records: list[FrameRecord] = []
    for frame in frames:
        detections = detector.detect(frame)
        frame.description = describe_detections(detections)
        tele = telemetry[frame.frame_id]
        update = ctx.process_frame(frame, tele, detections)
        engine.evaluate(frame.frame_id, frame.ts, ctx.clock.last, tele, update, ctx)
        frame.image = None  # free memory; the jpg is on disk
        frame.image_path = relative_to_root(frame.image_path)
        records.append(FrameRecord(frame, tele, detections, ctx.clock.last, ctx._iso(ctx.clock.last)))
    engine.evaluate(frames[-1].frame_id, frames[-1].ts, ctx.clock.last or 0, None, {"closed": ctx.finalize()}, ctx)
    log.info("Video %s: %d frames, %d events, %s", video_path.name, len(frames), len(ctx.events), engine.summary())
    return AnalysisResult(f"video_{video_path.stem}", ctx, engine, records, "video", start_date)


def record_video_sample(result: AnalysisResult, out_path: Path, zone: str, start_time: str) -> None:
    """Save a YOLO run's frames + detections so it can be replayed where YOLO is not installed."""
    from dataclasses import asdict

    out = {"name": result.name, "zone": zone, "start_time": start_time, "frames": [
        {"frame_id": r.frame.frame_id, "ts": r.frame.ts, "frame_number": r.frame.frame_number,
         "video_time_s": r.frame.video_time_s, "image_path": r.frame.image_path,
         "detections": [asdict(d) for d in r.detections]} for r in result.frames]}
    Path(out_path).write_text(json.dumps(out, indent=1), encoding="utf-8")


def replay_video_sample(sample_path: Path, start_date: str | None = None) -> AnalysisResult:
    """Rebuild a recorded YOLO session: saved detections, live context + alert logic."""
    from modules.detection import RecordedDetector

    data = json.loads(Path(sample_path).read_text(encoding="utf-8"))
    frames, by_frame = [], {}
    for f in data["frames"]:
        frames.append(Frame(frame_id=f["frame_id"], ts=f["ts"], image_path=f["image_path"], source="video",
                            frame_number=f["frame_number"], video_time_s=f["video_time_s"]))
        by_frame[f["frame_id"]] = [Detection(**{**d, "bbox": tuple(d["bbox"]) if d.get("bbox") else None})
                                   for d in f["detections"]]
    result = run_video_analysis(data["name"], start_date=start_date, detector=RecordedDetector(by_frame),
                                zone=data["zone"], start_time=data["start_time"], frames=frames)
    result.name = data["name"]
    return result


def analyse_scenario(scenario_path: Path, detector: Detector | None = None) -> ContextManager:
    """Context only (kept for callers that do not need alerts)."""
    return run_analysis(scenario_path, detector).context


def save_analysis(db: Database, result: AnalysisResult, session_id: str | None = None) -> str:
    """Write a whole run in one transaction. Re-saving the same session updates rows, never duplicates."""
    sid = session_id or result.name
    with db.transaction():
        db.save_session(sid, result.source, result.start_date)
        for r in result.frames:
            db.save_frame(sid, r.frame, r.telemetry, r.abs_s, r.dt)
            db.save_detections(sid, r.frame.frame_id, r.detections)
        for track in result.context.tracks.values():
            db.save_track(sid, track)
        for event in result.context.events.values():
            db.save_event(sid, event)
        for alert in result.alerts.alerts:
            db.save_alert(sid, alert)
    log.info("Saved session %s: %s", sid, db.counts(sid))
    return sid


def run_scenario(scenario_path: Path, db: Database, session_id: str | None = None) -> dict[str, int]:
    """Process one scenario end to end and store it. Returns row counts."""
    sid = save_analysis(db, run_analysis(scenario_path), session_id)
    return db.counts(sid)


def main() -> None:
    import config

    result = run_analysis(config.SCENARIO_DIR / "aerosentinel_day.json")
    with Database(config.DB_PATH) as db:
        db.init_schema()
        sid = save_analysis(db, result)
        print(f"Indexed session {sid!r} in {config.DB_PATH}: {db.counts(sid)}")
    out_dir = config.DATA_DIR / "events"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "aerosentinel_day_events.json").write_text(json.dumps({
        "summary": result.context.summary(),
        "events": [e.to_dict() for e in result.context.events.values()],
        "tracks": [t.to_dict() for t in result.context.tracks.values()],
    }, indent=2) + "\n", encoding="utf-8")
    (out_dir / "aerosentinel_day_alerts.json").write_text(json.dumps({
        "summary": result.alerts.summary(),
        "alerts": [a.to_dict() for a in result.alerts.alerts],
    }, indent=2) + "\n", encoding="utf-8")
    for a in result.alerts.alerts:
        print(f"#{a.alert_id} {a.ts} {a.severity.value:8} {a.category:22} {a.location:15} event={a.event_id} | {a.title}")
    print(f"Saved events and alerts to {out_dir}")


if __name__ == "__main__":
    main()


MAX_INJECT_CHARS = 300


def inject_frame(db: Database, session_id: str, description: str, zone: str, ts: str | None = None,
                 altitude: float | None = None, battery: float | None = None) -> dict:
    """Dynamic input: append one new frame to a simulated session and re-run the full pipeline.

    The session is rebuilt from the database (frames + telemetry) with the new frame added, so context,
    events and alerts are computed exactly as for recorded frames. Results go to '<session>_live'
    (the original session is never modified). Returns the new session id, frame id and new alerts.
    """
    import tempfile

    import config
    from modules.telemetry import TelemetrySimulator, format_ts, parse_ts

    description = (description or "").strip()
    if not description:
        raise ValueError("Describe what the frame shows.")
    if len(description) > MAX_INJECT_CHARS:
        raise ValueError(f"Keep the description under {MAX_INJECT_CHARS} characters.")
    if zone not in config.ZONES:
        raise ValueError(f"Unknown zone {zone!r}")
    from modules.agent import ZONE_WORDS
    text = description.lower()
    named = {ZONE_WORDS[w] for w in sorted(ZONE_WORDS, key=len, reverse=True) if w in text}
    if named and zone not in named:
        names = ", ".join(sorted(z.replace("_", " ") for z in named))
        raise ValueError(f"The description mentions {names} but the location is {zone.replace('_', ' ')}; "
                         "pick the matching location (it decides where the drone is and which rules apply).")
    session = next((s for s in db.sessions() if s["session_id"] == session_id), None)
    if session is None:
        raise ValueError(f"Unknown session {session_id!r}")
    if session["source"] != "simulated":
        raise ValueError("Frames can only be injected into simulated (text) sessions.")

    frames = db.frames_between("00:00:00", "23:59:59", session_id)
    tele = {t["frame_id"]: t for t in db.telemetry(session_id)}
    last = frames[-1]
    ts = ts or format_ts(parse_ts(last["ts"]) + 60)
    parse_ts(ts)  # validates HH:MM:SS
    prev = tele[last["frame_id"]]
    lat, lon = TelemetrySimulator()._to_latlon(*config.ZONE_OFFSETS_M[zone])
    keep = ("ts", "lat", "lon", "altitude", "speed", "heading", "battery", "zone")
    raw = [{"frame_id": f["frame_id"], "ts": f["ts"], "description": f["description"],
            "telemetry": {k: tele[f["frame_id"]][k] for k in keep}} for f in frames]
    new_id = last["frame_id"] + 1
    raw.append({"frame_id": new_id, "ts": ts, "description": description, "telemetry": {
        "ts": ts, "lat": lat, "lon": lon, "zone": zone, "heading": prev["heading"],
        "speed": 0.0 if zone == prev["zone"] else 3.0,
        "altitude": float(prev["altitude"] if altitude is None else altitude),
        "battery": float(prev["battery"] if battery is None else battery)}})

    live_id = session_id if session_id.endswith("_live") else f"{session_id}_live"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{live_id}.json"
        path.write_text(json.dumps({"name": live_id, "start_date": session["start_date"], "frames": raw}), encoding="utf-8")
        result = run_analysis(path)  # raises ValueError if the new time is out of order
    existing = db.alerts(live_id) or db.alerts(session_id)  # first injection: compare with the original session
    before = {a["alert_id"] for a in existing}
    with db.transaction():  # rebuilt from scratch: drop old live rows so nothing stale survives
        db.delete_session(live_id)
        save_analysis(db, result, live_id)
    new_alerts = [a.to_dict() for a in result.alerts.alerts if a.alert_id not in before]
    detections = next(r.detections for r in result.frames if r.frame.frame_id == new_id)
    log.info("Injected frame %s into %s: %d detections, %d new alerts", new_id, live_id, len(detections), len(new_alerts))
    return {"session_id": live_id, "frame_id": new_id, "ts": ts,
            "detections": [{"label": d.label, **{k: v for k, v in d.attributes.items() if v}} for d in detections],
            "new_alerts": new_alerts}
