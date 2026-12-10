"""The six dashboard pages. Every number and row comes from SQLite via modules.database."""
from __future__ import annotations

import importlib.util
import json
import re
from datetime import datetime, timedelta

import altair as alt
import pandas as pd
import streamlit as st

import config
from dashboard.ui import (
    ACTIVITY_COLOR, PAGES, SEV_COLOR, SEVERITIES, badge, bump_version, card, chips, esc, get_report, kpi,
    llm_available, page_header, pretty_zone, require_session, sev_badge, show_image, stat_grid,
)
from modules.agent import SecurityAgent
from modules.summary import describe, to_markdown

TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")


def _norm_time(text: str) -> str | None:
    m = TIME_RE.match(text.strip())
    return f"{int(m.group(1)):02d}:{m.group(2)}:{m.group(3) or '00'}" if m else None


def _all_frames(db, sid) -> list[dict]:
    return db.frames_between("00:00:00", "23:59:59", sid)


def _event_frame_map(db, sid) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for event_id, frame_id in db.conn.execute(
            "SELECT event_id, frame_id FROM event_frames WHERE session_id = ? ORDER BY frame_id", (sid,)):
        out.setdefault(event_id, []).append(frame_id)
    return out


def _alert_card(a: dict, actions: bool = False, key_prefix: str = "") -> None:
    sev = a["severity"]
    status = a.get("status", "active")
    status_html = "" if status == "active" else " " + badge(status, "#64748B")
    st.markdown(
        f'<div class="as-alert" style="--sev:{SEV_COLOR[sev]}">'
        f'{sev_badge(sev)}{status_html} <span class="as-mono">#{a["alert_id"]} · {esc(a["dt"] or a["ts"])} · '
        f'{esc(pretty_zone(a["location"]))} · {esc(a["category"])}</span>'
        f'<div class="as-alert-title">{esc(a["title"])}</div>'
        f'<p><span class="as-label">Why: </span>{esc(a["explanation"])}</p>'
        f'<p><span class="as-label">Recommended action: </span>{esc(a["recommended_action"])}</p></div>',
        unsafe_allow_html=True)
    if actions:
        db, sid = st.session_state["_db"], st.session_state["session_id"]
        c = st.columns([1.4, 1.1, 4])
        if status == "active":
            if c[0].button("Acknowledge", key=f"{key_prefix}ack{a['alert_id']}"):
                db.set_alert_status(sid, a["alert_id"], "acknowledged")
                bump_version()
                st.rerun()
            if c[1].button("Resolve", key=f"{key_prefix}res{a['alert_id']}"):
                db.set_alert_status(sid, a["alert_id"], "resolved")
                bump_version()
                st.rerun()
        elif c[0].button("Reopen", key=f"{key_prefix}reo{a['alert_id']}"):
            db.set_alert_status(sid, a["alert_id"], "active")
            bump_version()
            st.rerun()


def _chart(chart: alt.Chart, height: int = 240) -> None:
    st.altair_chart(chart.properties(height=height).configure_view(strokeWidth=0)
                    .configure_axis(labelColor="#94A3B8", titleColor="#94A3B8", gridColor="#1F2A44",
                                    domainColor="#1F2A44", labelLimit=240)
                    .configure_legend(labelColor="#CBD5E1", titleColor="#94A3B8"),
                    width="stretch")


# =========================================================================================
# PAGE 1: OVERVIEW
# =========================================================================================

def overview_page() -> None:
    page_header("Overview", "Monitoring session at a glance. All figures are read from the SQLite index.")
    ctx = require_session()
    if not ctx:
        return
    db, sid = ctx
    counts = db.counts(sid)
    alerts = db.alerts(sid)
    high_active = db.active_alerts(sid, "HIGH")
    critical = sum(a["severity"] == "CRITICAL" for a in alerts)

    c = st.columns(5)
    kpi(c[0], "Frames processed", counts["frames"], f"{counts['telemetry']} telemetry readings", "#3B82F6")
    kpi(c[1], "Objects detected", counts["detections"], f"{counts['tracks']} tracked objects", "#14B8A6")
    kpi(c[2], "Events", counts["events"], "grouped across frames", "#A855F7")
    kpi(c[3], "Alerts", counts["alerts"], f"{critical} critical", "#EAB308")
    kpi(c[4], "High-priority active", len(high_active), "HIGH + CRITICAL, unacknowledged",
        "#EF4444" if high_active else "#22C55E")

    report = get_report(db, sid)
    st.write("")
    left, right = st.columns([3, 2], gap="large")
    with left:
        st.subheader("In one sentence")
        card(f'<p style="margin:0;font-size:1.05rem;line-height:1.55">{esc(report.one_liner)}</p>'
             f'<div class="as-muted" style="margin-top:6px">{"AI-written, checked against stored facts" if report.one_liner_mode == "llm" else "Rule-based sentence from stored facts"}</div>')
        st.subheader("Session summary")
        p = report.period
        card(f'<div class="as-mono">{esc(p["start"])} → {esc(p["end"])} · {p["missions"]} missions · '
             f'{p["frames"]} frames</div><p style="margin-top:10px;line-height:1.6">{esc(report.executive_summary)}</p>'
             f'<div class="as-muted">{"AI-written, checked against stored facts" if report.summary_mode == "llm" else "Rule-based summary from stored facts"}</div>')
        for w in report.warnings:
            st.caption(w)
        st.subheader("Most serious alerts")
        top = sorted(high_active, key=lambda a: (-SEVERITIES[::-1].index(a["severity"]), a["alert_id"]))[:3]
        if not top:
            st.caption("No active high-priority alerts.")
        for a in top:
            _alert_card(a)
        if "alerts" in PAGES:
            st.page_link(PAGES["alerts"], label="Open all alerts →")
    with right:
        st.subheader("Alerts by severity")
        sev = pd.DataFrame([{"Severity": s, "Alerts": sum(a["severity"] == s for a in alerts)} for s in SEVERITIES])
        _chart(alt.Chart(sev).mark_bar(cornerRadiusEnd=4).encode(
            x=alt.X("Alerts:Q", axis=alt.Axis(tickMinStep=1)), y=alt.Y("Severity:N", sort=SEVERITIES, title=None),
            color=alt.Color("Severity:N", scale=alt.Scale(domain=list(SEV_COLOR), range=list(SEV_COLOR.values())),
                            legend=None), tooltip=["Severity", "Alerts"]), 170)
        st.subheader("Events by location")
        events = db.event_history(sid)
        if events:
            ev = pd.DataFrame([{"Zone": pretty_zone(e["zone"]), "Activity": e["activity"]} for e in events])
            _chart(alt.Chart(ev).mark_bar().encode(
                x=alt.X("count():Q", title="Events"), y=alt.Y("Zone:N", title=None, sort="-x"),
                color=alt.Color("Activity:N", scale=alt.Scale(domain=list(ACTIVITY_COLOR),
                                                              range=list(ACTIVITY_COLOR.values()))),
                tooltip=["Zone", "Activity", "count()"]), 200)

    st.subheader("Detections and drone health over the session")
    tele = db.telemetry(sid)
    a, b = st.columns(2, gap="large")
    with a:
        labels = db.label_counts(sid)
        if labels:
            _chart(alt.Chart(pd.DataFrame({"Object": list(labels), "Detections": list(labels.values())}))
                   .mark_bar(cornerRadiusEnd=4, color="#14B8A6").encode(
                       x=alt.X("Object:N", sort="-y", title=None), y="Detections:Q", tooltip=["Object", "Detections"]))
    with b:
        if tele:
            df = pd.DataFrame([{"Time": pd.to_datetime(t["dt"]) if t["dt"] else t["ts"], "Battery %": t["battery"],
                                "Altitude m": t["altitude"]} for t in tele]).melt("Time", var_name="Metric")
            _chart(alt.Chart(df).mark_line(point=True, strokeWidth=2).encode(
                x=alt.X("Time:T", title=None), y=alt.Y("value:Q", title=None),
                color=alt.Color("Metric:N", scale=alt.Scale(range=["#22C55E", "#3B82F6"])),
                tooltip=["Time:T", "Metric", "value"]))


# =========================================================================================
# PAGE 2: LIVE MONITORING
# =========================================================================================

def _property_map(tele: list[dict], upto: int) -> alt.Chart | None:
    if not tele:
        return None
    zones = {}
    for t in tele:
        zones.setdefault(t["zone"], (t["lat"], t["lon"]))
    zdf = pd.DataFrame([{"zone": pretty_zone(z), "lat": v[0], "lon": v[1]} for z, v in zones.items()])
    trail = pd.DataFrame([{"lat": t["lat"], "lon": t["lon"], "step": i} for i, t in enumerate(tele[:upto + 1])])
    now = trail.tail(1)
    # fixed extent = the whole property (all configured zones + margin), so hover drift of a few metres
    # does not get stretched across the chart
    from modules.telemetry import TelemetrySimulator
    corners = [TelemetrySimulator()._to_latlon(n, e) for n, e in config.ZONE_OFFSETS_M.values()]
    pad_lat = (max(c[0] for c in corners) - min(c[0] for c in corners)) * 0.2 or 0.0002
    pad_lon = (max(c[1] for c in corners) - min(c[1] for c in corners)) * 0.2 or 0.0002
    sx = alt.Scale(domain=[min(c[1] for c in corners) - pad_lon, max(c[1] for c in corners) + pad_lon])
    sy = alt.Scale(domain=[min(c[0] for c in corners) - pad_lat, max(c[0] for c in corners) + pad_lat])
    base_x, base_y = alt.X("lon:Q", scale=sx, axis=None), alt.Y("lat:Q", scale=sy, axis=None)
    zone_pts = alt.Chart(zdf).mark_circle(size=900, opacity=0.18, color="#3B82F6").encode(x=base_x, y=base_y)
    zone_txt = alt.Chart(zdf).mark_text(dy=-22, color="#94A3B8", fontSize=11).encode(x=base_x, y=base_y, text="zone")
    path = alt.Chart(trail.tail(12)).mark_line(color="#475569", strokeDash=[4, 3]).encode(x=base_x, y=base_y, order="step")
    drone = alt.Chart(now).mark_point(shape="triangle-up", size=260, filled=True, color="#F97316").encode(x=base_x, y=base_y)
    return zone_pts + zone_txt + path + drone


def live_page() -> None:
    page_header("Live monitoring", "Replay of the indexed patrol, frame by frame, with detections and telemetry.")
    ctx = require_session()
    if not ctx:
        return
    db, sid = ctx
    frames = _all_frames(db, sid)
    if not frames:
        st.warning("This session has no frames.")
        return
    n = len(frames)
    ss = st.session_state
    if ss.get("live_session") != sid:
        ss.live_session, ss.live_pos, ss.live_playing = sid, min(ss.pop("live_pos_target", 1), n), False
    ss.setdefault("live_speed", 1.0)

    c = st.columns([1, 1, 1, 1, 1, 2])
    if c[0].button("▶ Start", width="stretch", disabled=ss.live_playing, type="primary"):
        if ss.live_pos >= n:
            ss.live_pos = 1
        ss.live_playing = True
        st.rerun()
    if c[1].button("⏸ Pause", width="stretch", disabled=not ss.live_playing):
        ss.live_playing = False
        st.rerun()
    if c[2].button("⟲ Reset", width="stretch"):
        ss.live_playing, ss.live_pos = False, 1
        st.rerun()
    if c[3].button("◀ Prev", width="stretch", disabled=ss.live_pos <= 1):
        ss.live_playing, ss.live_pos = False, ss.live_pos - 1
        st.rerun()
    if c[4].button("Next ▶", width="stretch", disabled=ss.live_pos >= n):
        ss.live_playing, ss.live_pos = False, ss.live_pos + 1
        st.rerun()
    c[5].select_slider("Seconds per frame", options=[0.5, 1.0, 2.0, 3.0], key="live_speed")

    tele = db.telemetry(sid)
    tele_by_frame = {t["frame_id"]: t for t in tele}

    @st.fragment(run_every=ss.live_speed if ss.live_playing else None)
    def player() -> None:
        if ss.live_playing:
            if ss.get("_live_tick_started"):
                ss.live_pos = min(ss.live_pos + 1, n)
            ss._live_tick_started = True
            if ss.live_pos >= n:
                ss.live_playing, ss._live_tick_started = False, False
                st.rerun(scope="app")
        else:
            ss._live_tick_started = False
        st.slider("Frame position", 1, n, key="live_pos", disabled=ss.live_playing)
        f = db.get_frame(frames[ss.live_pos - 1]["frame_id"], sid)
        t = f["telemetry"] or {}
        state = '<span class="as-rec">● LIVE REPLAY</span>' if ss.live_playing else '<span class="as-muted">Paused</span>'

        left, right = st.columns([3, 2], gap="large")
        with left:
            if not show_image(f["image_path"], caption=f"Frame {f['frame_id']} · {f['ts']}"):
                st.markdown(
                    f'<div class="as-frame">{state} <span class="as-mono" style="float:right">frame {f["frame_id"]} / '
                    f'{frames[-1]["frame_id"]} · {esc(f["dt"] or f["ts"])}</span>'
                    f'<div class="as-muted" style="margin-top:14px">Camera: {esc(pretty_zone(f["zone"]))}</div>'
                    f'<div class="as-frame-desc">{esc(f["description"])}</div></div>', unsafe_allow_html=True)
            st.markdown("**Detected objects**")
            if f["detections"]:
                st.dataframe(pd.DataFrame([{
                    "Object": d["label"], "Colour": d["color"] or "-",
                    "Make/model": " ".join(x for x in (d["make"], d["model"]) if x) or "-",
                    "Action": d["action"] or "-", "Confidence": d["confidence"],
                    "Box": f"{d['x1']},{d['y1']},{d['x2']},{d['y2']}" if d["x1"] is not None else "-",
                    "Event": d["event_id"]} for d in f["detections"]]), hide_index=True, width="stretch")
            else:
                st.caption("No objects detected in this frame.")
            if f["alerts"]:
                st.markdown("**Alerts raised on this frame**")
                for a in f["alerts"]:
                    _alert_card(a)
        with right:
            st.markdown("**Drone telemetry**")
            stat_grid([("Altitude", f"{t.get('altitude', '-')} m"), ("Speed", f"{t.get('speed', '-')} m/s"),
                       ("Battery", f"{t.get('battery', '-')}%"), ("Heading", f"{t.get('heading', '-')}°"),
                       ("Zone", pretty_zone(t.get("zone"))), ("Frame", f"{ss.live_pos} of {n}")])
            st.markdown(f'<div class="as-mono" style="margin-top:8px">lat {t.get("lat")} · lon {t.get("lon")}</div>',
                        unsafe_allow_html=True)
            chart = _property_map(tele, next((i for i, x in enumerate(tele) if x["frame_id"] == f["frame_id"]), 0))
            if chart is not None:
                _chart(chart, 230)
            evs = db.events_for_frame(f["frame_id"], sid)
            st.markdown("**Events in this frame**")
            st.markdown(chips([f"event {e['event_id']}: {describe(e['label'], json.loads(e['attributes'] or '{}'))} "
                               f"{e['activity']}" for e in evs]) or '<span class="as-muted">None</span>',
                        unsafe_allow_html=True)
        _ = tele_by_frame  # telemetry indexed per frame for the map/cards above

    player()
    _inject_section(db, sid)
    _video_section(db)


def _inject_section(db, sid) -> None:
    """Dynamic input: describe a new frame and run it through detection, context, alerts and the index."""
    st.divider()
    st.subheader("Inject a frame")
    session = next((s for s in db.sessions() if s["session_id"] == sid), {})
    if session.get("source") != "simulated":
        st.caption("Frame injection works on simulated (text) sessions; pick one in the sidebar.")
        return
    last = _all_frames(db, sid)[-1]
    st.caption(f"Adds a frame after {last['ts']} and re-runs the whole pipeline on the session, so the new frame is "
               f"judged with full context (earlier sightings, open events). Results go to session '{sid.removesuffix('_live')}_live'; "
               "the original session is unchanged.")
    with st.form("inject_form", clear_on_submit=False):
        text = st.text_input("What does the camera see?", placeholder="e.g. Person in black hoodie standing near the main gate",
                             max_chars=300)
        c = st.columns(4)
        zone = c[0].selectbox("Location", config.ZONES, format_func=pretty_zone)
        nxt = (datetime.strptime(last["ts"], "%H:%M:%S") + timedelta(minutes=1)).strftime("%H:%M:%S")
        when = c[1].text_input("Time (HH:MM:SS)", nxt)
        alt = c[2].number_input("Drone altitude (m)", 0.0, 200.0, 45.0, 1.0)
        bat = c[3].number_input("Battery (%)", 0.0, 100.0, 80.0, 1.0)
        submitted = st.form_submit_button("Process frame", type="primary")
    if submitted:
        from modules.pipeline import inject_frame
        ts = _norm_time(when)
        try:
            if not ts:
                raise ValueError("Time must be HH:MM or HH:MM:SS.")
            with st.spinner("Running detection, context and alert rules..."):
                result = inject_frame(db, sid, text, zone, ts, altitude=alt, battery=bat)
        except ValueError as exc:
            st.error(str(exc))
            return
        bump_version()
        st.session_state["inject_result"] = result
        st.session_state.pending_session = result["session_id"]
        st.session_state.live_session = None  # jump the replay to the new frame on rerun
        st.session_state["live_pos_target"] = len(_all_frames(db, result["session_id"]))
        st.rerun()
    result = st.session_state.get("inject_result")
    if result and result["session_id"] == sid:
        objs = ", ".join(" ".join(str(v) for k, v in d.items() if k in ("color", "make", "model", "label")) +
                         (f" ({d['action']})" if d.get("action") else "") for d in result["detections"]) or "nothing"
        st.success(f"Frame {result['frame_id']} at {result['ts']} processed. Detected: {objs}. "
                   f"New alerts: {len(result['new_alerts'])}.")
        for a in result["new_alerts"]:
            _alert_card({**a, "status": "active", "abs_s": a["evidence"].get("abs_s")})


ALLOWED_VIDEO = {".mp4", ".mov", ".avi", ".mkv"}


def _save_upload(upload) -> "Path | None":
    """Store an upload under data/videos with a safe generated name (no user-controlled paths)."""
    import hashlib
    from pathlib import Path

    suffix = Path(upload.name).suffix.lower()
    if suffix not in ALLOWED_VIDEO:
        st.error("Unsupported file type.")
        return None
    data = upload.getvalue()
    stem = re.sub(r"[^A-Za-z0-9_-]", "_", Path(upload.name).stem)[:40] or "video"
    target = config.DATA_DIR / "videos" / f"{stem}_{hashlib.sha1(data).hexdigest()[:8]}{suffix}"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_bytes(data)
    except OSError as exc:
        st.error(f"Could not save the upload: {exc}")
        return None
    return target


def _video_section(db) -> None:
    st.divider()
    st.subheader("Video")
    videos = sorted((config.DATA_DIR / "videos").glob("*.mp4")) if (config.DATA_DIR / "videos").exists() else []
    yolo_ready = importlib.util.find_spec("ultralytics") is not None
    left, right = st.columns(2, gap="large")
    with left:
        if videos:
            choice = st.selectbox("Recorded video", videos, format_func=lambda p: p.name)
            st.video(str(choice))
        else:
            st.caption("No video files in data/videos.")
    with right:
        st.markdown("**Analyse a video with OpenCV + YOLO**")
        st.caption("Creates a new session from real frames: YOLO detections linked across frames, the drone simulated "
                   "hovering over the chosen location, then events and alerts. Vehicle make/model and personal "
                   "identity are not inferred.")
        if not yolo_ready:
            st.warning("YOLO is not installed here (`pip install ultralytics`). Recorded video can still be played.")
        upload = st.file_uploader("Upload a video", type=["mp4", "mov", "avi", "mkv"], disabled=not yolo_ready)
        o = st.columns(3)
        every = o[0].number_input("Seconds between frames", 1.0, 10.0, 1.0, 1.0, disabled=not yolo_ready)
        zone = o[1].selectbox("Camera watching", config.ZONES, format_func=pretty_zone,
                              index=config.ZONES.index(config.VIDEO_ZONE), disabled=not yolo_ready)
        start = o[2].text_input("Clock time of first frame", config.VIDEO_START_TIME, disabled=not yolo_ready,
                                help="Decides day/night rules, e.g. 23:50 for a night clip.")
        source = None
        if upload is not None:
            source = _save_upload(upload)
        elif videos:
            source = choice
        if st.button("Analyse video", disabled=not (yolo_ready and source), type="primary"):
            from modules.pipeline import run_video_analysis, save_analysis
            try:
                start_ts = _norm_time(start)
                if not start_ts:
                    raise ValueError("Clock time must be HH:MM or HH:MM:SS")
                with st.spinner(f"Running YOLO on {source.name}..."):
                    sid = save_analysis(db, run_video_analysis(source, sample_every_s=every, zone=zone,
                                                               start_time=start_ts))
            except Exception as exc:
                st.error(f"Video analysis failed: {exc}")
            else:
                st.session_state.pending_session = sid  # applied by the sidebar before its selectbox is drawn
                bump_version()
                st.success(f"Created session {sid}.")
                st.rerun()


# =========================================================================================
# PAGE 3: EVENT TIMELINE
# =========================================================================================

def timeline_page() -> None:
    page_header("Event timeline", "Detections grouped into events: one object, one zone, consecutive frames.")
    ctx = require_session()
    if not ctx:
        return
    db, sid = ctx
    events = db.event_history(sid)
    if not events:
        st.info("No events in this session.")
        return
    fmap = _event_frame_map(db, sid)
    rows = [{"event_id": e["event_id"], "object": e["label"], "description": describe(e["label"], e["attributes"]),
             "zone": e["zone"], "activity": e["activity"], "start_ts": e["start_ts"], "end_ts": e["end_ts"],
             "start_dt": e["start_dt"], "end_dt": e["end_dt"], "duration_s": e["duration_s"],
             "time_of_day": e["time_of_day"], "frames": fmap.get(e["event_id"], []),
             "identity": e["identity_evidence"], "track_id": e["track_id"]} for e in events]

    f = st.columns([2, 2, 2, 1, 2])
    objs = f[0].multiselect("Object type", sorted({r["object"] for r in rows}))
    zones = f[1].multiselect("Location", sorted({r["zone"] for r in rows}), format_func=pretty_zone)
    acts = f[2].multiselect("Activity", sorted({r["activity"] for r in rows}))
    tod = f[3].selectbox("Time", ["All", "day", "night"])
    max_d = max(r["duration_s"] for r in rows)
    min_d = f[4].slider("Minimum duration (s)", 0, max(max_d, 1), 0)
    sel = [r for r in rows if (not objs or r["object"] in objs) and (not zones or r["zone"] in zones)
           and (not acts or r["activity"] in acts) and (tod == "All" or r["time_of_day"] == tod)
           and r["duration_s"] >= min_d]
    st.caption(f"{len(sel)} of {len(rows)} events")
    if not sel:
        st.info("No events match these filters.")
        return

    if all(r["start_dt"] for r in sel):
        span = (pd.to_datetime(max(r["end_dt"] for r in sel)) - pd.to_datetime(min(r["start_dt"] for r in sel))).total_seconds()
        min_bar = max(60, span / 160)  # keep short events visible on long timelines
        gantt = pd.DataFrame([{
            "Object": f"#{r['track_id']} {r['description']}", "Start": pd.to_datetime(r["start_dt"]),
            "End": pd.to_datetime(r["start_dt"]) + timedelta(seconds=max(r["duration_s"], min_bar)),
            "Activity": r["activity"], "Zone": pretty_zone(r["zone"]), "Event": r["event_id"],
            "Duration (s)": r["duration_s"]} for r in sel])
        _chart(alt.Chart(gantt).mark_bar(cornerRadius=3).encode(
            x=alt.X("Start:T", title=None), x2="End:T", y=alt.Y("Object:N", title=None, sort=None),
            color=alt.Color("Activity:N", scale=alt.Scale(domain=list(ACTIVITY_COLOR), range=list(ACTIVITY_COLOR.values()))),
            tooltip=["Event", "Object", "Activity", "Zone", "Start:T", "Duration (s)"]),
            min(80 + 26 * len({g for g in gantt["Object"]}), 520))
        st.caption("Short events are drawn wider than they lasted so they stay visible; exact durations are in the table.")

    with st.expander("Activity log (one line per event and alert)", expanded=False):
        log_lines = get_report(db, sid).activity_log
        st.code("\n".join(f"[{i['dt'] or i['time']}] {i['line']}" for i in log_lines) or "(empty)", language=None)
        st.download_button("Download log (.txt)", "\n".join(f"[{i['dt'] or i['time']}] {i['line']}" for i in log_lines),
                           file_name=f"{sid}_activity_log.txt")

    table = pd.DataFrame([{
        "Event": r["event_id"], "Object": r["object"], "Description": r["description"], "Location": pretty_zone(r["zone"]),
        "Activity": r["activity"], "Start": r["start_dt"] or r["start_ts"], "End": r["end_dt"] or r["end_ts"],
        "Duration (s)": r["duration_s"], "Day/night": r["time_of_day"], "Frames": ", ".join(map(str, r["frames"])),
        "Identity evidence": r["identity"]} for r in sel])
    picked = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                          key="timeline_table")
    chosen = picked.selection.rows if picked and picked.selection else []
    if chosen:
        r = sel[chosen[0]]
        st.subheader(f"Event {r['event_id']}: {r['description']} {r['activity']} at {pretty_zone(r['zone'])}")
        a, b = st.columns(2, gap="large")
        with a:
            st.markdown("**Frames in this event**")
            for fr in db.frames_for_event(r["event_id"], sid):
                st.markdown(f'<span class="as-mono">{esc(fr["ts"])} · frame {fr["frame_id"]}</span> {esc(fr["description"])}',
                            unsafe_allow_html=True)
        with b:
            st.markdown("**Same object's history**")
            for h in db.event_history(sid, track_id=r["track_id"]):
                st.markdown(f'<span class="as-mono">{esc(h["start_ts"])}</span> {esc(h["activity"])} at '
                            f'{esc(pretty_zone(h["zone"]))} (event {h["event_id"]})', unsafe_allow_html=True)
            related = [x for x in db.alerts(sid) if x["event_id"] == r["event_id"]]
            for x in related:
                _alert_card(x)
    else:
        st.caption("Select a row to see the event's frames, the object's history and related alerts.")


# =========================================================================================
# PAGE 4: SECURITY ALERTS
# =========================================================================================

def alerts_page() -> None:
    page_header("Security alerts", "Raised by the deterministic rule engine. The AI assistant can explain them but never creates them.")
    ctx = require_session()
    if not ctx:
        return
    db, sid = ctx
    st.session_state["_db"] = db
    alerts = db.alerts(sid)
    c = st.columns(4)
    for col, s in zip(c, SEVERITIES):
        active = sum(a["severity"] == s and a["status"] == "active" for a in alerts)
        total = sum(a["severity"] == s for a in alerts)
        kpi(col, s.capitalize(), active, f"active · {total} total", SEV_COLOR[s])
    st.write("")
    f = st.columns([3, 3, 2])
    sev = f[0].multiselect("Severity", SEVERITIES, default=SEVERITIES)
    cats = f[1].multiselect("Category", sorted({a["category"] for a in alerts}))
    status = f[2].selectbox("Status", ["Active", "Acknowledged", "Resolved", "All"])
    shown = [a for a in alerts if a["severity"] in sev and (not cats or a["category"] in cats)
             and (status == "All" or a["status"] == status.lower())]
    shown.sort(key=lambda a: (SEVERITIES.index(a["severity"]), -(a["abs_s"] or 0)))
    st.caption(f"{len(shown)} alerts")
    if not shown:
        st.info("No alerts match these filters.")
    left, right = st.columns([3, 2], gap="large")
    with left:
        for a in shown:
            _alert_card(a, actions=True, key_prefix="ap_")
            with st.expander("Evidence", expanded=False):
                ev = json.loads(a["evidence"] or "{}")
                st.json({k: v for k, v in ev.items() if k != "abs_s"})
                if a["event_id"]:
                    for fr in db.frames_for_event(a["event_id"], sid):
                        st.markdown(f'<span class="as-mono">{esc(fr["ts"])} · frame {fr["frame_id"]}</span> '
                                    f'{esc(fr["description"])}', unsafe_allow_html=True)
    with right:
        if alerts:
            st.subheader("Alerts over time")
            df = pd.DataFrame([{"Time": pd.to_datetime(a["dt"]) if a["dt"] else a["ts"], "Severity": a["severity"],
                                "Category": a["category"], "Title": a["title"], "Alert": a["alert_id"]} for a in alerts])
            _chart(alt.Chart(df).mark_circle(size=220, opacity=0.9).encode(
                x=alt.X("Time:T", title=None), y=alt.Y("Category:N", title=None),
                color=alt.Color("Severity:N", scale=alt.Scale(domain=list(SEV_COLOR), range=list(SEV_COLOR.values()))),
                tooltip=["Alert", "Time:T", "Severity", "Title"]), 260)
            st.subheader("By category")
            _chart(alt.Chart(df).mark_bar(cornerRadiusEnd=4).encode(
                x=alt.X("count():Q", title="Alerts", axis=alt.Axis(tickMinStep=1)), y=alt.Y("Category:N", title=None),
                color=alt.Color("Severity:N", scale=alt.Scale(domain=list(SEV_COLOR), range=list(SEV_COLOR.values())))),
                200)


# =========================================================================================
# PAGE 5: FRAME EXPLORER
# =========================================================================================

def explorer_page() -> None:
    page_header("Frame explorer", "Search the frame-by-frame index by object, time, location, text or frame id.")
    ctx = require_session()
    if not ctx:
        return
    db, sid = ctx
    mode = st.radio("Search by", ["Object", "Time range", "Location", "Text", "Frame ID"], horizontal=True)
    results: list[dict] | None = None
    error = None
    c = st.columns([2, 2, 1])
    if mode == "Object":
        labels = list(db.label_counts(sid))
        if not labels:
            st.info("No detections in this session.")
            return
        label = c[0].selectbox("Object type", labels)
        colors = ["Any"] + db.detection_colors(sid, label)
        color = c[1].selectbox("Colour", colors)
        results = db.frames_by_object(label, sid, color=None if color == "Any" else color)
    elif mode == "Time range":
        start = c[0].text_input("From (HH:MM or HH:MM:SS)", "23:55")
        end = c[1].text_input("To", "00:10")
        s, e = _norm_time(start), _norm_time(end)
        if not s or not e:
            error = "Enter times as HH:MM or HH:MM:SS (24-hour)."
        else:
            results = db.frames_between(s, e, sid)
            if s > e:
                c[2].caption("Range wraps past midnight.")
    elif mode == "Location":
        zones = sorted({f["zone"] for f in _all_frames(db, sid) if f["zone"]})
        zone = c[0].selectbox("Location", zones, format_func=pretty_zone)
        results = db.frames_by_location(zone, sid)
    elif mode == "Text":
        q = c[0].text_input("Words in the frame description", "hoodie")
        results = db.search_text(q, sid) if q.strip() else []
    else:
        ids = [f["frame_id"] for f in _all_frames(db, sid)]
        fid = c[0].number_input("Frame ID", min_value=min(ids), max_value=max(ids), value=min(ids), step=1)
        one = db.get_frame(int(fid), sid)
        results = [one] if one else []

    if error:
        st.error(error)
        return
    st.caption(f"{len(results)} matching frames")
    if not results:
        st.info("No frames match this search.")
        return
    objects = db.objects_by_frame(sid)
    events_by_frame: dict[int, list[int]] = {}
    for ev, frames in _event_frame_map(db, sid).items():
        for fr in frames:
            events_by_frame.setdefault(fr, []).append(ev)
    table = pd.DataFrame([{"Frame": f["frame_id"], "Time": f["ts"], "Date": (f["dt"] or "")[:10],
                           "Location": pretty_zone(f["zone"]), "Description": f["description"],
                           "Objects": objects.get(f["frame_id"], "-"),
                           "Events": ", ".join(map(str, events_by_frame.get(f["frame_id"], []))) or "-"}
                          for f in results])
    picked = st.dataframe(table, hide_index=True, width="stretch", on_select="rerun", selection_mode="single-row",
                          key=f"explorer_{mode}")
    rows = picked.selection.rows if picked and picked.selection else []
    target = results[rows[0]]["frame_id"] if rows else (results[0]["frame_id"] if len(results) == 1 else None)
    if target is None:
        st.caption("Select a row to open the frame.")
        return
    f = db.get_frame(target, sid)
    st.subheader(f"Frame {f['frame_id']} · {f['dt'] or f['ts']} · {pretty_zone(f['zone'])}")
    a, b = st.columns([3, 2], gap="large")
    with a:
        if not show_image(f["image_path"]):
            card(f'<div class="as-frame-desc">{esc(f["description"])}</div>')
        if f["detections"]:
            st.dataframe(pd.DataFrame([{"Object": d["label"], "Colour": d["color"] or "-", "Action": d["action"] or "-",
                                        "Confidence": d["confidence"], "Event": d["event_id"], "Track": d["track_id"]}
                                       for d in f["detections"]]), hide_index=True, width="stretch")
        else:
            st.caption("No objects detected.")
    with b:
        t = f["telemetry"]
        if t:
            card(f'<div class="as-label">Telemetry</div><div class="as-mono" style="margin-top:6px">'
                 f'altitude {t["altitude"]} m · speed {t["speed"]} m/s · heading {t["heading"]}°<br>'
                 f'battery {t["battery"]}% · lat {t["lat"]} · lon {t["lon"]}</div>')
        for a_ in f["alerts"]:
            _alert_card(a_)


# =========================================================================================
# PAGE 6: AI ASSISTANT
# =========================================================================================

SUGGESTIONS = ["What objects were detected?", "How many times did the blue truck appear?",
               "What happened near the main gate?", "Were there suspicious activities during nighttime?",
               "Show all high-priority alerts.", "What happened between 23:55 and 00:10?"]


def assistant_page() -> None:
    page_header("AI assistant", "Ask about the surveillance history. Every answer is built from database tool calls.")
    ctx = require_session()
    if not ctx:
        return
    db, sid = ctx
    ss = st.session_state
    agent_key, chat_key = f"agent::{sid}", f"chat::{sid}"
    if agent_key not in ss:
        ss[agent_key] = SecurityAgent(db, sid)
    ss.setdefault(chat_key, [])
    agent: SecurityAgent = ss[agent_key]

    top = st.columns([4, 1, 1])
    mode = f"LLM · {agent.llm.provider} · {agent.llm.model}" if agent.llm.available else "Rule-based fallback (no LLM key)"
    top[0].markdown(badge(mode, "#22C55E" if agent.llm.available else "#EAB308"), unsafe_allow_html=True)
    if top[1].button("Session summary", width="stretch"):
        r = get_report(db, sid, force=True)
        ss[chat_key] += [{"role": "user", "content": "Summarize the monitoring session."},
                         {"role": "assistant", "content": r.executive_summary + "\n\n**Significant events**\n" +
                          "\n".join(f"- `{i['time']}` {i['text']} ({i['ref']})" for i in r.timeline),
                          "mode": r.summary_mode, "tools": [{"name": "session_summarizer", "args": {}}],
                          "evidence": {"facts": r.facts()}, "warnings": r.warnings}]
    if top[2].button("Clear chat", width="stretch"):
        ss[chat_key], agent.history = [], []
        st.rerun()

    question = None
    if not ss[chat_key]:
        st.caption("Try one of these:")
        cols = st.columns(3)
        for i, s in enumerate(SUGGESTIONS):
            if cols[i % 3].button(s, key=f"sugg{i}", width="stretch"):
                question = s

    for msg in ss[chat_key]:
        _render_message(msg)

    typed = st.chat_input("Ask about objects, vehicles, locations, times or alerts...")
    question = typed or question
    if question and agent.llm.available:
        import time
        recent = [t for t in ss.setdefault("_ask_times", []) if time.time() - t < 60]
        if len(recent) >= config.ASSISTANT_MAX_PER_MINUTE:
            st.warning(f"Limit of {config.ASSISTANT_MAX_PER_MINUTE} AI questions per minute reached; try again shortly.")
            question = None
        ss["_ask_times"] = recent + ([time.time()] if question else [])
    if question:
        user = {"role": "user", "content": question}
        _render_message(user)
        with st.spinner("Retrieving evidence from the index..."):
            ans = agent.ask(question)
        reply = {"role": "assistant", "content": ans.answer, "mode": ans.mode, "tools": ans.tool_calls,
                 "evidence": ans.evidence, "warnings": ans.warnings}
        ss[chat_key] += [user, reply]
        _render_message(reply)


def _render_message(msg: dict) -> None:
    with st.chat_message(msg["role"], avatar="🛰️" if msg["role"] == "assistant" else None):
        st.markdown(msg["content"])
        if msg["role"] == "assistant":
            tools = ", ".join(t["name"] for t in msg.get("tools", [])) or "none"
            st.caption(f"{'AI answer' if msg.get('mode') == 'llm' else 'Rule-based answer'} · evidence from: {tools}")
            for w in msg.get("warnings", []):
                st.caption(f"⚠️ {w}")
            if msg.get("evidence"):
                with st.expander("Evidence retrieved from SQLite"):
                    st.json(msg["evidence"], expanded=False)


def download_summary_button(db, sid) -> None:
    r = get_report(db, sid)
    st.download_button("Download session summary", to_markdown(r), file_name=f"{sid}_summary.md", width="stretch")
