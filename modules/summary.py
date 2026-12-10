"""Session summarisation: a structured report built from stored evidence, plus an executive summary.

Layer 1 (deterministic): objects, vehicles, people, locations, suspicious events, alerts, telemetry and a
chronological timeline, all computed from SQLite (events, tracks, detections, alerts, telemetry) - not
from concatenated frame text.
Layer 2 (optional LLM): a short executive summary written ONLY from layer-1 facts. It is checked: any
time or number not present in the facts rejects it, and the deterministic summary is used instead.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from typing import Any

import config
from modules.database import Database
from modules.events import VEHICLE_LABELS
from modules.llm_client import LLMClient, LLMError
from modules.logger import get_logger

log = get_logger(__name__)

SEVERITIES = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?\b")


def describe(label: str, attrs: dict[str, Any]) -> str:
    """'blue Ford F150 truck', 'person in black clothing'. People are never identified, only described."""
    if label == "person":
        return f"person in {attrs['color']} clothing" if attrs.get("color") else "person (no description)"
    words = " ".join(str(a) for a in (attrs.get("color"), attrs.get("make"), attrs.get("model")) if a)
    return f"{words} {label}" if words else f"{label} (no description)"


def _trip_times(events: list[dict], activities: tuple[str, ...]) -> list[str]:
    """Start times of entries (or exits); one trip seen in two zones within the event gap counts once."""
    times, last = [], None
    for e in events:
        if e["activity"] not in activities:
            continue
        if last is None or e["start_abs_s"] - last > config.EVENT_MAX_GAP_S:
            times.append(e["start_ts"])
        last = e["end_abs_s"]
    return times


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:]


def _span(e: dict) -> str:
    return e["start_ts"] if e["start_ts"] == e["end_ts"] else f"{e['start_ts']}-{e['end_ts']}"


@dataclass
class SessionReport:
    session_id: str
    period: dict[str, Any]
    objects: dict[str, Any]
    vehicles: list[dict[str, Any]]
    people: dict[str, Any]
    locations: list[dict[str, Any]]
    suspicious_events: list[dict[str, Any]]
    alerts: dict[str, Any]
    telemetry: dict[str, Any]
    timeline: list[dict[str, Any]]
    activity_log: list[dict[str, Any]] = field(default_factory=list)
    executive_summary: str = ""
    one_liner: str = ""  # one-sentence summary of the whole video/session
    summary_mode: str = "deterministic"  # "deterministic" | "llm"
    one_liner_mode: str = "deterministic"
    warnings: list[str] = field(default_factory=list)

    def facts(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("executive_summary", "summary_mode", "warnings", "one_liner", "one_liner_mode", "activity_log"):
            d.pop(k)
        return d


class SessionSummarizer:
    def __init__(self, db: Database, session_id: str | None = None, llm: LLMClient | None = None) -> None:
        self.db = db
        sessions = db.sessions()
        self.session_id = session_id or (sessions[-1]["session_id"] if sessions else None)
        if not self.session_id:
            raise ValueError("No sessions in the database; run the pipeline first.")
        self.llm = llm or LLMClient()

    # --- evidence ----------------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        sid = self.session_id
        frames = self.db.frames_between("00:00:00", "23:59:59", sid)
        fmap: dict[int, list[int]] = defaultdict(list)
        for event_id, frame_id in self.db.conn.execute(
                "SELECT event_id, frame_id FROM event_frames WHERE session_id = ? ORDER BY frame_id", (sid,)):
            fmap[event_id].append(frame_id)
        events = self.db.event_history(sid)
        for e in events:
            e["frame_ids"] = fmap.get(e["event_id"], [])
        alerts = self.db.alerts(sid)
        for a in alerts:
            a["evidence"] = json.loads(a["evidence"] or "{}")
        return {"frames": frames, "events": events, "tracks": self.db.get_tracks(sid), "alerts": alerts,
                "telemetry": self.db.telemetry(sid), "labels": self.db.label_counts(sid)}

    # --- sections ----------------------------------------------------------------------

    @staticmethod
    def _period(frames: list[dict], telemetry: list[dict]) -> dict[str, Any]:
        missions, prev = 0, None
        for t in telemetry:
            if prev is None or (t["abs_s"] - prev) > config.SIM_RECHARGE_GAP_S:
                missions += 1
            prev = t["abs_s"]
        return {"start": frames[0]["dt"] or frames[0]["ts"] if frames else None,
                "end": frames[-1]["dt"] or frames[-1]["ts"] if frames else None,
                "frames": len(frames), "missions": missions,
                "crosses_midnight": bool(frames and frames[0]["dt"] and frames[-1]["dt"]
                                         and frames[0]["dt"][:10] != frames[-1]["dt"][:10])}

    @staticmethod
    def _objects(d: dict) -> dict[str, Any]:
        tracks = d["tracks"]
        identified = [describe(t["label"], t["attributes"]) for t in tracks if t["identity_evidence"] == "stated_make_model"]
        return {
            "detections_by_type": d["labels"],
            "distinct_described_objects": sorted({describe(t["label"], t["attributes"]) for t in tracks
                                                  if t["identity_evidence"] != "none"}),
            "undescribed_sightings": dict(Counter(t["label"] for t in tracks if t["identity_evidence"] == "none")),
            "identified_by_make_model": identified,
            "empty_frames": len({f["frame_id"] for f in d["frames"]}
                                - {fid for e in d["events"] for fid in e["frame_ids"]}),
        }

    @staticmethod
    def _vehicles(d: dict, alert_by_track: dict[int, list[dict]]) -> list[dict[str, Any]]:
        out = []
        for t in d["tracks"]:
            if t["label"] not in VEHICLE_LABELS:
                continue
            evs = [e for e in d["events"] if e["track_id"] == t["track_id"]]
            out.append({
                "track_id": t["track_id"], "vehicle": describe(t["label"], t["attributes"]),
                "identity_evidence": t["identity_evidence"], "sightings": len(evs),
                "entries": _trip_times(evs, ("entering", "passing_through")),
                "exits": _trip_times(evs, ("leaving", "passing_through")),
                "entry_count": t["entry_count"], "exit_count": t["exit_count"],
                "zones": t["zones_visited"], "first_seen": t["first_seen_ts"], "last_seen": t["last_seen_ts"],
                "night_movement": any(e["time_of_day"] == "night" and e["activity"] in ("moving", "leaving", "entering")
                                      for e in evs),
                "alert_ids": [a["alert_id"] for a in alert_by_track.get(t["track_id"], [])],
            })
        return sorted(out, key=lambda v: (-v["sightings"], v["track_id"]))

    @staticmethod
    def _people(d: dict, alert_by_track: dict[int, list[dict]]) -> dict[str, Any]:
        events = [e for e in d["events"] if e["label"] == "person"]
        described = []
        for t in d["tracks"]:
            if t["label"] != "person" or t["identity_evidence"] == "none":
                continue
            evs = [e for e in events if e["track_id"] == t["track_id"]]
            described.append({
                "track_id": t["track_id"], "person": describe("person", t["attributes"]),
                "activities": [f"{e['activity']} at {e['zone']} {_span(e)}" for e in evs],
                "zones": t["zones_visited"], "alert_ids": [a["alert_id"] for a in alert_by_track.get(t["track_id"], [])],
            })
        return {"person_events": len(events),
                "by_activity": dict(Counter(e["activity"] for e in events)),
                "day_events": sum(e["time_of_day"] == "day" for e in events),
                "night_events": sum(e["time_of_day"] == "night" for e in events),
                "described_people": described,
                "note": "People are described by clothing colour only; no one is identified. Undescribed "
                        "sightings cannot be linked, so they may be the same or different people."}

    @staticmethod
    def _locations(d: dict) -> list[dict[str, Any]]:
        out = []
        for zone in config.ZONES:
            evs = [e for e in d["events"] if e["zone"] == zone]
            als = [a for a in d["alerts"] if a["location"] == zone]
            frames = [f for f in d["frames"] if f["zone"] == zone]
            if not frames:
                continue
            top = max(als, key=lambda a: SEVERITIES.index(a["severity"]))["severity"] if als else None
            out.append({"zone": zone, "frames_observed": len(frames), "events": len(evs),
                        "activities": dict(Counter(e["activity"] for e in evs)),
                        "alerts": len(als), "highest_severity": top,
                        "restricted": zone in config.RESTRICTED_ZONES})
        return sorted(out, key=lambda z: (-(SEVERITIES.index(z["highest_severity"]) + 1 if z["highest_severity"] else 0),
                                           -z["events"]))

    @staticmethod
    def _suspicious(d: dict) -> list[dict[str, Any]]:
        """Events behind HIGH/CRITICAL alerts, plus loitering / restricted / night movement events."""
        alert_events = defaultdict(list)
        for a in d["alerts"]:
            if a["event_id"]:
                alert_events[a["event_id"]].append(a)
        out = []
        for e in d["events"]:
            linked = [a for a in alert_events.get(e["event_id"], []) if a["severity"] in ("HIGH", "CRITICAL")]
            reasons = []
            if linked:
                reasons.append("linked to " + ", ".join(f"{a['severity']} alert #{a['alert_id']}" for a in linked))
            if e["activity"] == "loitering":
                reasons.append(f"loitering for {e['duration_s'] // 60} min")
            if e["zone"] in config.RESTRICTED_ZONES and e["time_of_day"] == "night":
                reasons.append("in restricted zone at night")
            if e["time_of_day"] == "night" and e["label"] in VEHICLE_LABELS and e["activity"] in ("moving", "leaving", "entering"):
                reasons.append("vehicle moving at night")
            if reasons:
                out.append({"event_id": e["event_id"], "what": describe(e["label"], e["attributes"]),
                            "activity": e["activity"], "zone": e["zone"], "when": _span(e),
                            "start_dt": e["start_dt"], "frame_ids": e["frame_ids"], "why": "; ".join(reasons)})
        return out

    @staticmethod
    def _alerts(d: dict) -> dict[str, Any]:
        alerts = sorted(d["alerts"], key=lambda a: (-SEVERITIES.index(a["severity"]), a["abs_s"] or 0))
        return {"total": len(alerts),
                "by_severity": {s: sum(a["severity"] == s for a in alerts) for s in SEVERITIES},
                "active": sum(a["status"] == "active" for a in alerts),
                "items": [{k: a[k] for k in ("alert_id", "ts", "severity", "category", "location", "title",
                                             "explanation", "recommended_action", "status")} for a in alerts],
                "source": "deterministic rule engine (no LLM)"}

    @staticmethod
    def _telemetry(d: dict) -> dict[str, Any]:
        rows = d["telemetry"]
        if not rows:
            return {"readings": 0}
        alts, bats = [r["altitude"] for r in rows], [r["battery"] for r in rows]
        zone_share = Counter(r["zone"] for r in rows)
        drone_alerts = [a for a in d["alerts"] if a["category"] in ("unsafe_altitude", "low_battery")]
        lo, hi = config.SAFE_ALTITUDE_RANGE_M
        return {"readings": len(rows),
                "altitude_m": {"min": min(alts), "max": max(alts), "avg": round(sum(alts) / len(alts), 1)},
                "altitude_always_safe": all(lo <= a <= hi for a in alts),
                "battery_pct": {"min": min(bats), "max": max(bats)},
                "max_speed_mps": max(r["speed"] for r in rows),
                "coverage_by_zone": {z: zone_share[z] for z in config.ZONES if z in zone_share},
                "drone_alerts": [a["alert_id"] for a in drone_alerts]}

    @staticmethod
    def _timeline(d: dict) -> list[dict[str, Any]]:
        """Chronological significant items: every alert, every vehicle entry/exit, loitering, restricted entries."""
        items: list[tuple[int, int, dict]] = []
        alerted_events = {a["event_id"] for a in d["alerts"] if a["event_id"]}
        for e in d["events"]:
            significant = (e["activity"] in ("entering", "leaving", "passing_through", "loitering")
                           or e["zone"] in config.RESTRICTED_ZONES or e["event_id"] in alerted_events)
            if not significant:
                continue
            items.append((e["start_abs_s"], 1, {
                "time": e["start_ts"], "dt": e["start_dt"], "kind": "event", "ref": f"event {e['event_id']}",
                "text": f"{describe(e['label'], e['attributes'])} {e['activity']} at {e['zone']}"
                        + (f" ({_span(e)}, {e['duration_s']} s)" if e["duration_s"] else ""),
                "frames": e["frame_ids"]}))
        for a in d["alerts"]:
            items.append((a["abs_s"] or 0, 0, {
                "time": a["ts"], "dt": a["dt"], "kind": f"alert {a['severity']}", "ref": f"alert #{a['alert_id']}",
                "text": a["title"], "frames": [a["frame_id"]] if a["frame_id"] else []}))
        return [i for _, _, i in sorted(items, key=lambda x: (x[0], -x[1]))]

    # --- report ------------------------------------------------------------------------

    def build(self, use_llm: bool = True) -> SessionReport:
        d = self._load()
        by_track: dict[int, list[dict]] = defaultdict(list)
        for a in d["alerts"]:
            if a["track_id"]:
                by_track[a["track_id"]].append(a)
        report = SessionReport(
            session_id=self.session_id, period=self._period(d["frames"], d["telemetry"]),
            objects=self._objects(d), vehicles=self._vehicles(d, by_track), people=self._people(d, by_track),
            locations=self._locations(d), suspicious_events=self._suspicious(d), alerts=self._alerts(d),
            telemetry=self._telemetry(d), timeline=self._timeline(d))
        report.activity_log = self._activity_log(d)
        report.executive_summary = self.deterministic_summary(report)
        report.one_liner = self.deterministic_one_liner(report)
        if use_llm:
            self._llm_summary(report)
            self._llm_one_liner(report)
        return report

    @staticmethod
    def _activity_log(d: dict) -> list[dict[str, Any]]:
        """Log lines in the assignment's format: 'Blue Ford F150 truck spotted at garage, 08:04.'
        One line per event (not per frame) and one per alert, in time order."""
        verbs = {"entering": "entering at", "leaving": "leaving from", "passing_through": "passing through",
                 "loitering": "loitering at", "parked": "parked at", "stationary": "stationary at",
                 "moving": "moving at", "present": "spotted at"}
        rows: list[tuple[int, int, dict]] = []
        for e in d["events"]:
            who = describe(e["label"], e["attributes"]).replace(" (no description)", "")
            span = e["start_ts"][:5] if e["start_ts"] == e["end_ts"] else f"{e['start_ts'][:5]}-{e['end_ts'][:5]}"
            rows.append((e["start_abs_s"], 1, {
                "time": e["start_ts"], "dt": e["start_dt"], "kind": "log", "ref": f"event {e['event_id']}",
                "line": f"{who[:1].upper() + who[1:]} {verbs.get(e['activity'], 'spotted at')} "
                        f"{e['zone'].replace('_', ' ')}, {span}."}))
        for a in d["alerts"]:
            rows.append((a["abs_s"] or 0, 2, {
                "time": a["ts"], "dt": a["dt"], "kind": f"alert {a['severity']}", "ref": f"alert #{a['alert_id']}",
                "line": f"ALERT {a['severity']}: {a['title']}, {a['ts'][:5]}."}))
        return [r for _, _, r in sorted(rows, key=lambda x: (x[0], x[1]))]

    @staticmethod
    def deterministic_one_liner(r: SessionReport) -> str:
        """One sentence: what was watched, the main repeat visitor, the most serious alert, total alerts."""
        p, a = r.period, r.alerts
        parts = [f"Across {p['missions']} drone mission{'s' if p['missions'] != 1 else ''} and {p['frames']} frames"]
        repeat = [v for v in r.vehicles if v["entry_count"] >= config.REPEAT_VEHICLE_MIN_ENTRIES]
        if repeat:
            parts.append(f"the {repeat[0]['vehicle']} entered {repeat[0]['entry_count']} times")
        serious = [i for i in a["items"] if i["severity"] in ("CRITICAL", "HIGH")]
        if serious:
            first = min(serious, key=lambda i: i["alert_id"])
            parts.append(f"activity escalated from {_lower_first(first['title'])} at {first['ts'][:5]}")
        tail = (f"{a['total']} alert{'s' if a['total'] != 1 else ''} ({a['by_severity']['CRITICAL']} critical)"
                if a["total"] else "no alerts")
        return ", ".join(parts) + f", with {tail} raised."

    def _llm_one_liner(self, report: SessionReport) -> None:
        if not self.llm.available:
            return
        facts = json.dumps(report.facts(), default=str)
        try:
            text = self.llm.complete(
                "Write ONE sentence (max 40 words) summarising this drone surveillance session/video for a property "
                "owner. Use only these facts, keep times and counts exact, people described only by clothing:\n"
                + facts, system="You are a precise security analyst. You never invent facts.").strip()
        except LLMError as exc:
            report.warnings.append(f"One-sentence summary: LLM failed ({exc}); rule-based sentence shown.")
            return
        problems = self.validate(text, facts)
        if text.count(". ") > 0 or len(text.split()) > 50:
            problems.append("not one sentence")
        if problems:
            report.warnings.append("One-sentence summary rejected (" + "; ".join(problems) + ").")
            return
        report.one_liner, report.one_liner_mode = text, "llm"

    @staticmethod
    def deterministic_summary(r: SessionReport) -> str:
        p, a, t = r.period, r.alerts, r.telemetry
        sentences = [f"The drone flew {p['missions']} patrol missions from {p['start']} to {p['end']}, "
                     f"indexing {p['frames']} frames across {len(r.locations)} zones."]
        repeat = [v for v in r.vehicles if v["entry_count"] >= config.REPEAT_VEHICLE_MIN_ENTRIES]
        if repeat:
            sentences.append("; ".join(f"The {v['vehicle']} entered {v['entry_count']} times "
                                       f"({', '.join(v['entries'])}) and left {v['exit_count']} times"
                                       for v in repeat) + ".")
        crit = [i for i in a["items"] if i["severity"] in ("CRITICAL", "HIGH")]
        if crit:
            first, last = min(crit, key=lambda i: i["alert_id"]), max(crit, key=lambda i: i["alert_id"])
            sentences.append(f"The most serious activity ran from {first['ts']} to {last['ts']}: "
                             + "; ".join(f"{_lower_first(i['title'])} ({i['severity']})"
                                         for i in sorted(crit, key=lambda i: i["alert_id"])) + ".")
        sentences.append(f"{a['total']} alerts were raised ({a['by_severity']['CRITICAL']} critical, "
                         f"{a['by_severity']['HIGH']} high, {a['by_severity']['MEDIUM']} medium, "
                         f"{a['by_severity']['LOW']} low).")
        if t.get("readings"):
            health = ("altitude stayed within the safe range" if t["altitude_always_safe"]
                      else "altitude left the safe range")
            sentences.append(f"Drone health was normal: {health} ({t['altitude_m']['min']}-{t['altitude_m']['max']} m) "
                             f"and battery never fell below {t['battery_pct']['min']}%."
                             if not t["drone_alerts"] else
                             f"Drone health needs attention: {health}; see alerts {t['drone_alerts']}.")
        return " ".join(sentences)

    def _llm_summary(self, report: SessionReport) -> None:
        if not self.llm.available:
            report.warnings.append(f"LLM unavailable ({self.llm.why_unavailable()}); deterministic summary shown.")
            return
        facts = json.dumps(report.facts(), default=str)
        try:
            text = self.llm.complete(
                "Write an executive summary (3-5 sentences, plain English, no lists) of this drone security "
                "session for a property owner. Cover vehicles, people, suspicious events, alerts and drone health. "
                "Use ONLY these facts; keep every time and count exact; say 'may' for anything not certain; "
                "describe people only by clothing; do not add new alerts or recommendations.\n" + facts,
                system="You are a precise security analyst. You never invent facts.")
        except LLMError as exc:
            report.warnings.append(f"LLM request failed ({exc}); deterministic summary shown.")
            return
        problems = self.validate(text, facts)
        if problems:
            report.warnings.append("LLM summary rejected (" + "; ".join(problems) + "); deterministic summary shown.")
            return
        report.executive_summary, report.summary_mode = text.strip(), "llm"

    @staticmethod
    def validate(text: str, facts_json: str) -> list[str]:
        """Every time and every number in the LLM text must appear in the facts."""
        problems = []
        if not text or not text.strip():
            return ["empty"]
        if len(text) > 1500:
            problems.append("too long")
        for m in TIME_RE.finditer(text):
            if f"{int(m.group(1)):02d}:{m.group(2)}" not in facts_json:
                problems.append(f"unknown time {m.group(0)}")
        no_times = TIME_RE.sub(" ", text)
        fact_numbers = set(re.findall(r"\d+(?:\.\d+)?", facts_json))
        for n in re.findall(r"\b\d+(?:\.\d+)?\b", no_times):
            if n not in fact_numbers:
                problems.append(f"unknown number {n}")
        return problems


def to_markdown(r: SessionReport) -> str:
    """Report as Markdown (download from the dashboard, or paste into the PDF report)."""
    lines = [f"# AeroSentinel session summary: {r.session_id}", "",
             f"Period: {r.period['start']} to {r.period['end']} · {r.period['missions']} missions · "
             f"{r.period['frames']} frames", "", f"**In one sentence:** {r.one_liner}", "",
             "## Executive summary", "", r.executive_summary,
             f"\n_Summary written by: {'LLM, checked against the facts' if r.summary_mode == 'llm' else 'rule-based generator'}._",
             "", "## Significant events (chronological)", ""]
    lines += [f"- **{i['time']}** [{i['kind']}] {i['text']} ({i['ref']})" for i in r.timeline]
    lines += ["", "## Activity log", ""]
    lines += [f"- {i['line']} ({i['ref']})" for i in r.activity_log]
    lines += ["", "## Vehicles", ""]
    def times(label: str, values: list[str]) -> str:
        return f"{label} {len(values)}x" + (f" ({', '.join(values)})" if values else "")

    lines += [f"- {v['vehicle']} (identity: {v['identity_evidence']}): {v['sightings']} sighting(s), "
              f"{times('entered', v['entries'])}, {times('left', v['exits'])}; zones {', '.join(v['zones'])}"
              for v in r.vehicles]
    lines += ["", "## People", "", f"{r.people['person_events']} person events ({r.people['day_events']} day, "
              f"{r.people['night_events']} night). {r.people['note']}", ""]
    lines += [f"- {p['person']}: " + "; ".join(p["activities"]) for p in r.people["described_people"]]
    lines += ["", "## Locations", ""]
    lines += [f"- {z['zone']}: {z['frames_observed']} frames, {z['events']} events, {z['alerts']} alerts"
              + (f" (highest {z['highest_severity']})" if z["highest_severity"] else "") for z in r.locations]
    lines += ["", "## Suspicious events", ""]
    lines += [f"- {s['when']} {s['what']} {s['activity']} at {s['zone']}: {s['why']} (frames {', '.join(map(str, s['frame_ids']))})"
              for s in r.suspicious_events] or ["- None"]
    lines += ["", "## Alerts", ""]
    lines += [f"- #{a['alert_id']} {a['ts']} {a['severity']} {a['category']} at {a['location']}: {a['explanation']} "
              f"Action: {a['recommended_action']}" for a in r.alerts["items"]] or ["- None"]
    t = r.telemetry
    if t.get("readings"):
        lines += ["", "## Drone telemetry", "",
                  f"{t['readings']} readings; altitude {t['altitude_m']['min']}-{t['altitude_m']['max']} m "
                  f"(always safe: {t['altitude_always_safe']}); battery {t['battery_pct']['min']}-"
                  f"{t['battery_pct']['max']}%; max speed {t['max_speed_mps']} m/s; coverage {t['coverage_by_zone']}."]
    return "\n".join(lines) + "\n"
