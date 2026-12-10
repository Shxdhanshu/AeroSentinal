"""[8] AI agent: answers questions about surveillance history using read-only SQLite tools.

Rules the agent follows:
  * Evidence first: every answer is built from tool results (SQLite), never from memory.
  * Only read-only tools exist. The LLM cannot create, change or escalate alerts; alerts come
    from the deterministic AlertEngine and are only *reported* here.
  * Answers separate what was observed from what is interpreted.
  * Any time or frame id in an LLM answer that is not in the retrieved evidence is flagged.
  * No API key or a failed request -> a rule-based fallback answers from the same tools.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Callable

import config
from modules.database import Database
from modules.detection import COLORS, NOUN_TO_LABEL
from modules.llm_client import LLMClient, LLMError
from modules.logger import get_logger

log = get_logger(__name__)

ZONE_WORDS = {"gate": "main_gate", "main gate": "main_gate", "garage": "garage", "parking": "parking",
              "restricted": "restricted_zone"}
SEVERITIES = ["LOW", "MEDIUM", "HIGH", "CRITICAL"]
MAX_QUESTION_CHARS = 500
PRONOUNS = {"it", "its", "that", "they", "them", "this", "those", "he", "she", "him", "her"}
TIME_RE = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?\b")

SYSTEM_PROMPT = """You are AeroSentinel, a security analyst for a drone that patrols one property.

Rules:
1. Always call tools to get evidence from the database before answering. Never answer from memory.
2. Only mention objects, events, times, frame ids and alerts that appear in tool results.
   If the tools return nothing relevant, say so plainly.
3. Structure answers as:
   Observed: facts from the tools, with times and frame/event/alert ids.
   Interpretation: what it might mean, clearly marked as uncertain (e.g. "may", "possibly").
   Recommended actions: only from alerts returned by get_alerts / search tools, citing the alert id
   and the evidence in its explanation. Do not invent new alerts or change their severity.
4. Identity: "identity_evidence" says how sure a link between sightings is. "stated_make_model" is strong;
   "appearance" means same label + colour only (could be different objects); never claim to know
   who a person is. Colour on a person means clothing colour.
5. Times are HH:MM:SS; dt gives the full date (the session can cross midnight).
6. Be brief and plain. No markdown tables."""


def _norm_time(value: str) -> str:
    """'23:55' -> '23:55:00'; ISO datetimes pass through."""
    m = TIME_RE.fullmatch(value.strip())
    if m:
        return f"{int(m.group(1)):02d}:{m.group(2)}:{m.group(3) or '00'}"
    return value.strip()


def _cap(items: list, limit: int = config.AGENT_MAX_ITEMS) -> dict[str, Any]:
    return {"count": len(items), "items": items[:limit], "truncated": len(items) > limit}


@dataclass
class AgentAnswer:
    question: str
    answer: str
    mode: str  # "llm" | "fallback"
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)


class SecurityAgent:
    def __init__(self, db: Database, session_id: str | None = None, llm: LLMClient | None = None) -> None:
        self.db = db
        sessions = db.sessions()
        self.session_id = session_id or (sessions[-1]["session_id"] if sessions else None)
        if not self.session_id:
            raise ValueError("No sessions in the database; run the pipeline first.")
        self.llm = llm or LLMClient()
        self.history: list[dict[str, str]] = []  # past user/assistant turns for follow-ups
        self.focus: dict[str, str | None] = {}  # last object/zone discussed, for "it"/"there" follow-ups
        self.tools: dict[str, Callable[..., dict]] = {
            "search_frames_by_object": self.search_frames_by_object,
            "search_frames_by_time": self.search_frames_by_time,
            "get_event_history": self.get_event_history,
            "get_object_tracks": self.get_object_tracks,
            "get_alerts": self.get_alerts,
            "get_telemetry": self.get_telemetry,
            "get_monitoring_summary": self.get_monitoring_summary,
        }

    # ======================================================================================
    # Tools (read-only)
    # ======================================================================================

    def _event_frame_map(self) -> dict[int, list[int]]:
        rows = self.db.conn.execute(
            "SELECT event_id, frame_id FROM event_frames WHERE session_id = ? ORDER BY frame_id", (self.session_id,))
        out: dict[int, list[int]] = {}
        for event_id, frame_id in rows:
            out.setdefault(event_id, []).append(frame_id)
        return out

    @staticmethod
    def _frame(f: dict) -> dict:
        return {k: f[k] for k in ("frame_id", "ts", "dt", "zone", "description")}

    def _event(self, e: dict, frames: dict[int, list[int]]) -> dict:
        a = e["attributes"]
        return {"event_id": e["event_id"], "track_id": e["track_id"], "object": e["label"], "color": a.get("color"),
                "make": a.get("make"), "model": a.get("model"), "zone": e["zone"], "activity": e["activity"],
                "start_ts": e["start_ts"], "end_ts": e["end_ts"], "start_dt": e["start_dt"], "end_dt": e["end_dt"],
                "duration_s": e["duration_s"], "time_of_day": e["time_of_day"],
                "identity_evidence": e["identity_evidence"], "frame_ids": frames.get(e["event_id"], [])}

    @staticmethod
    def _alert(a: dict) -> dict:
        return {k: a[k] for k in ("alert_id", "ts", "dt", "severity", "category", "location", "event_id",
                                  "frame_id", "title", "explanation", "recommended_action", "status")}

    def search_frames_by_object(self, object_type: str, color: str | None = None) -> dict:
        frames = self.db.frames_by_object(object_type, self.session_id, color=color)
        return {"object_type": object_type, "color": color, "frames": _cap([self._frame(f) for f in frames])}

    def search_frames_by_time(self, start: str, end: str) -> dict:
        start, end = _norm_time(start), _norm_time(end)
        fmap = self._event_frame_map()
        return {
            "start": start, "end": end,
            "frames": _cap([self._frame(f) for f in self.db.frames_between(start, end, self.session_id)]),
            "events": _cap([self._event(e, fmap) for e in self.db.events_between(start, end, self.session_id)]),
            "alerts": _cap([self._alert(a) for a in self.db.alerts_between(start, end, self.session_id)]),
        }

    def get_event_history(self, object_type: str | None = None, color: str | None = None, zone: str | None = None,
                          activity: str | None = None, time_of_day: str | None = None,
                          track_id: int | None = None) -> dict:
        rows = self.db.event_history(self.session_id, track_id=track_id, label=object_type, zone=zone, activity=activity)
        if color:
            rows = [r for r in rows if (r["attributes"].get("color") or "") == color.lower()]
        if time_of_day:
            rows = [r for r in rows if r["time_of_day"] == time_of_day]
        fmap = self._event_frame_map()
        return {"filters": {k: v for k, v in dict(object_type=object_type, color=color, zone=zone, activity=activity,
                                                    time_of_day=time_of_day, track_id=track_id).items() if v},
                "events": _cap([self._event(r, fmap) for r in rows])}

    def get_object_tracks(self, object_type: str, color: str | None = None) -> dict:
        """Long-term identity: how often the same object appeared, entered and left."""
        tracks = self.db.get_tracks(self.session_id, label=object_type)
        if color:
            tracks = [t for t in tracks if (t["attributes"].get("color") or "") == color.lower()]
        fmap = self._event_frame_map()
        out = []
        for t in tracks:
            events = self.db.event_history(self.session_id, track_id=t["track_id"])
            out.append({
                "track_id": t["track_id"], "object": t["label"], "attributes": t["attributes"],
                "identity_evidence": t["identity_evidence"], "sightings": t["sightings"],
                "entry_count": t["entry_count"], "exit_count": t["exit_count"], "zones_visited": t["zones_visited"],
                "first_seen_ts": t["first_seen_ts"], "last_seen_ts": t["last_seen_ts"],
                "events": [{"event_id": e["event_id"], "zone": e["zone"], "activity": e["activity"],
                            "start_dt": e["start_dt"], "start_ts": e["start_ts"],
                            "frame_ids": fmap.get(e["event_id"], [])} for e in events],
            })
        note = ("Tracks with identity_evidence 'none' are separate sightings that cannot be linked; "
                "they may be the same or different objects.")
        return {"object_type": object_type, "color": color, "tracks": _cap(out), "note": note}

    def get_alerts(self, min_severity: str = "LOW", category: str | None = None,
                   include_acknowledged: bool = False) -> dict:
        min_severity = min_severity.upper()
        if min_severity not in SEVERITIES:
            raise ValueError(f"min_severity must be one of {SEVERITIES}")
        if include_acknowledged:
            rows = [a for a in self.db.alerts(self.session_id, category)
                    if SEVERITIES.index(a["severity"]) >= SEVERITIES.index(min_severity)]
            rows.sort(key=lambda a: (-SEVERITIES.index(a["severity"]), -(a["abs_s"] or 0)))
        else:
            rows = [a for a in self.db.active_alerts(self.session_id, min_severity)
                    if not category or a["category"] == category]
        return {"min_severity": min_severity, "alerts": _cap([self._alert(a) for a in rows]),
                "source": "deterministic rule engine"}

    def get_telemetry(self, start: str | None = None, end: str | None = None, frame_id: int | None = None) -> dict:
        rows = self.db.telemetry(self.session_id, start and _norm_time(start), end and _norm_time(end), frame_id)
        if not rows:
            return {"rows": _cap([]), "stats": None}
        alts, bats = [r["altitude"] for r in rows], [r["battery"] for r in rows]
        stats = {"frames": len(rows), "altitude_m": {"min": min(alts), "max": max(alts)},
                 "battery_pct": {"min": min(bats), "max": max(bats)},
                 "zones": sorted({r["zone"] for r in rows}), "first": rows[0]["dt"] or rows[0]["ts"],
                 "last": rows[-1]["dt"] or rows[-1]["ts"]}
        keep = ("frame_id", "ts", "dt", "zone", "lat", "lon", "altitude", "speed", "heading", "battery")
        return {"stats": stats, "rows": _cap([{k: r[k] for k in keep} for r in rows])}

    def get_monitoring_summary(self) -> dict:
        """Deterministic overview of the session (no LLM)."""
        sid = self.session_id
        frames = self.db.frames_between("00:00:00", "23:59:59", sid)
        events = self.db.event_history(sid)
        tracks = self.db.get_tracks(sid)
        alerts = self.db.alerts(sid)
        linked = [t for t in tracks if t["identity_evidence"] != "none"]
        repeat = [{"track_id": t["track_id"], "object": t["label"], "attributes": t["attributes"],
                   "sightings": t["sightings"], "entries": t["entry_count"], "exits": t["exit_count"],
                   "identity_evidence": t["identity_evidence"]}
                  for t in linked if t["sightings"] >= 2 and t["label"] in ("car", "truck", "van", "bus", "motorcycle")]
        return {
            "session_id": sid,
            "first_frame": frames[0]["dt"] or frames[0]["ts"] if frames else None,
            "last_frame": frames[-1]["dt"] or frames[-1]["ts"] if frames else None,
            "frames": len(frames),
            "empty_frames": len(frames) - len(self.db.objects_by_frame(sid)),
            "zones": sorted({f["zone"] for f in frames if f["zone"]}),
            "detections_by_object": self.db.label_counts(sid),
            "tracked_objects_by_type": dict(Counter(t["label"] for t in tracks)),
            "events_by_activity": dict(Counter(e["activity"] for e in events)),
            "night_events": sum(e["time_of_day"] == "night" for e in events),
            "repeat_vehicles": repeat,
            "loitering_events": [{"event_id": e["event_id"], "zone": e["zone"], "start_dt": e["start_dt"],
                                  "end_dt": e["end_dt"], "duration_s": e["duration_s"]}
                                 for e in events if e["activity"] == "loitering"],
            "alerts_by_severity": {s: sum(a["severity"] == s for a in alerts) for s in SEVERITIES},
            "top_alerts": [self._alert(a) for a in sorted(alerts, key=lambda a: -SEVERITIES.index(a["severity"]))[:3]],
            "note": "tracked_objects_by_type counts label-only sightings separately, so people may be over-counted.",
        }

    # ======================================================================================
    # Tool schemas for the LLM
    # ======================================================================================

    @staticmethod
    def tool_schemas() -> list[dict[str, Any]]:
        def fn(name, desc, props, required=()):
            return {"type": "function", "function": {"name": name, "description": desc, "parameters": {
                "type": "object", "properties": props, "required": list(required)}}}
        s = {"type": "string"}
        return [
            fn("search_frames_by_object", "Frames where an object type was detected (person, car, truck, van...).",
               {"object_type": s, "color": s}, ["object_type"]),
            fn("search_frames_by_time", "Frames, events and alerts between two times. HH:MM or HH:MM:SS (wraps past "
               "midnight if end < start) or ISO datetimes.", {"start": s, "end": s}, ["start", "end"]),
            fn("get_event_history", "Grouped events (one object, one zone, consecutive frames) with activity and duration.",
               {"object_type": s, "color": s, "zone": {"type": "string", "enum": config.ZONES},
                "activity": {"type": "string", "enum": ["entering", "leaving", "passing_through", "loitering",
                                                         "parked", "stationary", "moving", "present"]},
                "time_of_day": {"type": "string", "enum": ["day", "night"]}, "track_id": {"type": "integer"}}),
            fn("get_object_tracks", "How many times the same object appeared, entered and left, with identity evidence.",
               {"object_type": s, "color": s}, ["object_type"]),
            fn("get_alerts", "Security/safety alerts from the deterministic rule engine, most severe first.",
               {"min_severity": {"type": "string", "enum": SEVERITIES}, "category": s,
                "include_acknowledged": {"type": "boolean"}}),
            fn("get_telemetry", "Drone telemetry (position, altitude, speed, battery, zone) for a time range or frame.",
               {"start": s, "end": s, "frame_id": {"type": "integer"}}),
            fn("get_monitoring_summary", "Overview of the whole session: counts, repeat vehicles, loitering, alerts.", {}),
        ]

    def run_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        tool = self.tools.get(name)
        if tool is None:
            return {"error": f"Unknown tool {name!r}. Available: {sorted(self.tools)}"}
        if "_invalid_json" in args:
            return {"error": "Arguments were not valid JSON."}
        try:
            return tool(**args)
        except (TypeError, ValueError) as exc:
            return {"error": f"Bad arguments for {name}: {exc}"}
        except Exception as exc:  # database or unexpected error: report it to the LLM, never crash the chat
            log.exception("Tool %s failed", name)
            return {"error": f"{name} failed: {exc.__class__.__name__}"}

    # ======================================================================================
    # Answering
    # ======================================================================================

    def ask(self, question: str) -> AgentAnswer:
        question = question.strip()
        if not question:
            return AgentAnswer(question, "Please ask a question about the surveillance session.", "fallback")
        if len(question) > MAX_QUESTION_CHARS:
            return AgentAnswer(question[:80] + "...", f"Please keep questions under {MAX_QUESTION_CHARS} characters.",
                               "fallback", warnings=["question too long"])
        if not self.llm.available:
            answer = self._fallback(question)
            answer.warnings.append(f"LLM unavailable ({self.llm.why_unavailable()}); used rule-based answers.")
        else:
            try:
                answer = self._ask_llm(question)
            except LLMError as exc:
                answer = self._fallback(question)
                answer.warnings.append(f"LLM request failed ({exc}); used rule-based answers.")
        self.history += [{"role": "user", "content": question}, {"role": "assistant", "content": answer.answer}]
        self.history = self.history[-2 * config.AGENT_HISTORY_TURNS:]
        return answer

    def _system_message(self) -> dict[str, str]:
        s = self.get_monitoring_summary()
        context = {k: s[k] for k in ("session_id", "first_frame", "last_frame", "frames", "zones")}
        return {"role": "system", "content": f"{SYSTEM_PROMPT}\n\nSession: {json.dumps(context)}"}

    def _ask_llm(self, question: str) -> AgentAnswer:
        messages = [self._system_message(), *self.history, {"role": "user", "content": question}]
        result = AgentAnswer(question, "", "llm")
        nudged = False
        for _ in range(config.AGENT_MAX_TOOL_ROUNDS):
            reply = self.llm.chat(messages, self.tool_schemas())
            if reply.tool_calls:
                messages.append({"role": "assistant", "content": reply.content or None,
                                 "tool_calls": reply.raw_message.get("tool_calls") or [
                                     {"id": c.id, "type": "function",
                                      "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                                     for c in reply.tool_calls]})
                for call in reply.tool_calls:
                    output = self.run_tool(call.name, call.arguments)
                    result.tool_calls.append({"name": call.name, "args": call.arguments})
                    result.evidence[f"{len(result.tool_calls)}:{call.name}"] = output
                    messages.append({"role": "tool", "tool_call_id": call.id,
                                     "content": json.dumps(output, default=str)})
                continue
            if not result.tool_calls and not nudged:  # evidence first: insist once
                nudged = True
                messages.append({"role": "user", "content": "Call a tool to get evidence from the database first."})
                continue
            if not result.tool_calls:
                fb = self._fallback(question)
                fb.warnings.append("LLM answered without retrieving evidence; used rule-based answer instead.")
                return fb
            result.answer = reply.content.strip()
            result.warnings += self._unverified(result.answer, result.evidence)
            if result.warnings:
                result.answer += "\n\nNote: not found in the retrieved evidence, treat as unverified: " + \
                    ", ".join(w.split(": ", 1)[1] for w in result.warnings)
            return result
        raise LLMError("Too many tool rounds without a final answer")

    @staticmethod
    def _unverified(answer: str, evidence: dict[str, Any]) -> list[str]:
        """Times and frame ids the LLM mentions must exist in the evidence it retrieved."""
        blob = json.dumps(evidence, default=str)
        missing = []
        for m in TIME_RE.finditer(answer):
            hhmm = f"{int(m.group(1)):02d}:{m.group(2)}"
            if hhmm not in blob:
                missing.append(m.group(0))
        known_frames = set(re.findall(r'"frame_ids?": \[?([\d, ]+)', blob))
        frame_ids = {int(x) for group in known_frames for x in re.findall(r"\d+", group)}
        frame_ids |= {int(x) for x in re.findall(r'"frame_id": (\d+)', blob)}
        for m in re.finditer(r"\bframes? #?(\d+)", answer, re.I):
            if int(m.group(1)) not in frame_ids:
                missing.append(f"frame {m.group(1)}")
        return [f"unverified: {x}" for x in dict.fromkeys(missing)]

    # ======================================================================================
    # Rule-based fallback (no LLM): same tools, templated answers
    # ======================================================================================

    @staticmethod
    def _parse_object(q: str) -> tuple[str | None, str | None]:
        words = re.findall(r"[a-z]+", q)
        label = next((NOUN_TO_LABEL[w] for w in words if w in NOUN_TO_LABEL), None)
        color = next((w for w in words if w in COLORS), None)
        return label, color

    @staticmethod
    def _parse_zone(q: str) -> str | None:
        for word in sorted(ZONE_WORDS, key=len, reverse=True):
            if word in q:
                return ZONE_WORDS[word]
        return None

    def _call(self, ans: AgentAnswer, name: str, **args: Any) -> dict:
        out = self.run_tool(name, args)
        ans.tool_calls.append({"name": name, "args": args})
        ans.evidence[f"{len(ans.tool_calls)}:{name}"] = out
        return out

    def _fallback(self, question: str) -> AgentAnswer:
        q = question.lower()
        ans = AgentAnswer(question, "", "fallback")
        times = [m.group(0) for m in TIME_RE.finditer(q)]
        label, color = self._parse_object(q)
        zone = self._parse_zone(q)
        words = set(re.findall(r"[a-z]+", q))
        if not label and not zone and words & PRONOUNS and self.focus:  # follow-up: "when did it leave?"
            label, color, zone = self.focus.get("label"), self.focus.get("color"), self.focus.get("zone")
            ans.warnings.append(f"Follow-up: using '{' '.join(x for x in (color, label or zone) if x)}' from the previous question.")
        if label or zone:
            self.focus = {"label": label, "color": color, "zone": zone}

        if len(times) >= 2:
            ans.answer = self._fb_time(ans, times[0], times[1])
        elif len(times) == 1:
            ans.answer = self._fb_around(ans, times[0])
        elif "summar" in q or "overview" in q or "report" in q:
            ans.answer = self._fb_summary(ans)
        elif "alert" in q or "priority" in q or "urgent" in q:
            level = "HIGH" if any(w in q for w in ("high", "priority", "critical", "urgent", "serious")) else "LOW"
            ans.answer = self._fb_alerts(ans, level)
        elif label and any(w in q for w in ("how many", "times", "appear", "count", "often", "leave", "left",
                                                 "enter", "arrive", "come back", "came back", "return")):
            ans.answer = self._fb_tracks(ans, label, color)
        elif label and "event" in q:
            ans.answer = self._fb_object_events(ans, label, color)
        elif "night" in q or "suspicious" in q or "unusual" in q:
            ans.answer = self._fb_night(ans)
        elif any(w in q for w in ("telemetry", "battery", "altitude", "drone")):
            ans.answer = self._fb_telemetry(ans)
        elif zone:
            ans.answer = self._fb_zone(ans, zone)
        elif "object" in q or "detected" in q or "what did" in q or "see" in q:
            ans.answer = self._fb_objects(ans)
        elif label:
            ans.answer = self._fb_frames(ans, label, color)
        else:
            ans.answer = ("I could not match that question to the data. Try: what objects were detected, how many "
                          "times did the blue truck appear, what happened near the main gate, show high-priority "
                          "alerts, what happened between 23:55 and 00:10, or summarize the surveillance.")
        return ans

    @staticmethod
    def _alert_lines(alerts: list[dict]) -> list[str]:
        return [f"- #{a['alert_id']} {a['severity']} {a['category']} at {a['location']} {a['ts']}: {a['explanation']} "
                f"-> {a['recommended_action']}" for a in alerts]

    @staticmethod
    def _event_line(e: dict) -> str:
        who = " ".join(x for x in (e["color"], e["make"], e["model"]) if x)
        who = (f"person in {e['color']} clothing" if e["object"] == "person" and e["color"]
               else f"{who} {e['object']}".strip())
        span = e["start_ts"] if e["start_ts"] == e["end_ts"] else f"{e['start_ts']}-{e['end_ts']} ({e['duration_s']} s)"
        return f"- {span} {who}: {e['activity']} in {e['zone']} (event {e['event_id']}, frames {e['frame_ids']})"

    def _fb_objects(self, ans: AgentAnswer) -> str:
        s = self._call(ans, "get_monitoring_summary")
        counts = ", ".join(f"{k}: {v}" for k, v in s["detections_by_object"].items())
        return (f"Observed: {s['frames']} frames ({s['empty_frames']} empty). Detections by type: {counts}.\n"
                f"\nInterpretation: these are detections per frame, not unique objects; the same truck or person "
                f"seen in several frames is counted each time.")

    def _fb_tracks(self, ans: AgentAnswer, label: str, color: str | None) -> str:
        out = self._call(ans, "get_object_tracks", object_type=label, color=color)
        tracks = out["tracks"]["items"]
        name = f"{color + ' ' if color else ''}{label}"
        if not tracks:
            return f"Observed: no {name} was detected in this session."
        lines = []
        for t in tracks:
            desc = " ".join(str(v) for v in (t["attributes"].get("color"), t["attributes"].get("make"),
                                              t["attributes"].get("model")) if v) or "unlabelled"
            entries = [e["start_ts"] for e in t["events"] if e["activity"] in ("entering", "passing_through")]
            exits = [e["start_ts"] for e in t["events"] if e["activity"] in ("leaving", "passing_through")]
            frames = sorted({f for e in t["events"] for f in e["frame_ids"]})
            lines.append(f"- Track {t['track_id']} ({desc} {t['object']}): seen in {t['sightings']} events, "
                         f"frames {frames}; entered {t['entry_count']}x ({', '.join(entries) or '-'}), "
                         f"left {t['exit_count']}x ({', '.join(exits) or '-'}). Identity: {t['identity_evidence']}.")
        weak = any(t["identity_evidence"] in ("appearance", "none") for t in tracks)
        interp = ("Interpretation: 'appearance' or 'none' identity means these sightings may be different objects."
                  if weak else "Interpretation: sightings are linked by the stated make/model, so they are very "
                  "likely the same vehicle.")
        return f"Observed ({name}):\n\n" + "\n".join(lines) + "\n\n" + interp

    def _fb_zone(self, ans: AgentAnswer, zone: str) -> str:
        events = self._call(ans, "get_event_history", zone=zone)["events"]["items"]
        alerts = [a for a in self._call(ans, "get_alerts", include_acknowledged=True)["alerts"]["items"]
                  if a["location"] == zone]
        if not events:
            return f"Observed: no activity was recorded at {zone}."
        text = f"Observed at {zone} ({len(events)} events):\n\n" + "\n".join(self._event_line(e) for e in events)
        if alerts:
            text += "\n\nAlerts at this location:\n" + "\n".join(self._alert_lines(alerts))
        return text

    def _fb_object_events(self, ans: AgentAnswer, label: str, color: str | None) -> str:
        events = self._call(ans, "get_event_history", object_type=label, color=color)["events"]["items"]
        name = f"{color + ' ' if color else ''}{label}"
        if not events:
            return f"Observed: no {name} events."
        return f"Observed: {len(events)} {name} events:\n\n" + "\n".join(self._event_line(e) for e in events)

    def _fb_alerts(self, ans: AgentAnswer, level: str) -> str:
        alerts = self._call(ans, "get_alerts", min_severity=level)["alerts"]["items"]
        if not alerts:
            return f"Observed: no active alerts at {level} or above."
        return (f"Active alerts ({level} and above, most severe first), from the deterministic rule engine:\n\n"
                + "\n".join(self._alert_lines(alerts)))

    def _fb_night(self, ans: AgentAnswer) -> str:
        events = self._call(ans, "get_event_history", time_of_day="night")["events"]["items"]
        alerts = [a for a in self._call(ans, "get_alerts", include_acknowledged=True)["alerts"]["items"]
                  if a["severity"] in ("HIGH", "CRITICAL")]
        if not events and not alerts:
            return "Observed: no night-time activity was recorded."
        text = f"Observed at night ({len(events)} events):\n\n" + "\n".join(self._event_line(e) for e in events)
        if alerts:
            text += "\n\nHigh/critical alerts:\n" + "\n".join(self._alert_lines(alerts))
            text += ("\n\nInterpretation: the alerts above are what the rules flagged as suspicious; links between "
                     "events (e.g. same person, connected vehicle movement) are possible, not confirmed.")
        return text

    def _fb_time(self, ans: AgentAnswer, start: str, end: str) -> str:
        out = self._call(ans, "search_frames_by_time", start=start, end=end)
        frames, events, alerts = (out[k]["items"] for k in ("frames", "events", "alerts"))
        if not frames:
            return f"Observed: no frames between {out['start']} and {out['end']}."
        text = f"Observed between {out['start']} and {out['end']}: {len(frames)} frames.\n\n"
        text += "\n".join(f"- {f['ts']} frame {f['frame_id']} ({f['zone']}): {f['description']}" for f in frames)
        if events:
            text += "\n\nEvents:\n" + "\n".join(self._event_line(e) for e in events)
        if alerts:
            text += "\n\nAlerts:\n" + "\n".join(self._alert_lines(alerts))
        return text

    def _fb_around(self, ans: AgentAnswer, when: str, minutes: int = 5) -> str:
        """One time in the question: look at a window around it (wraps past midnight)."""
        from modules.telemetry import format_ts, parse_ts

        centre = parse_ts(_norm_time(when))
        start, end = format_ts(centre - minutes * 60), format_ts(centre + minutes * 60)
        return f"Showing {minutes} minutes either side of {_norm_time(when)}.\n\n" + self._fb_time(ans, start, end)

    def _fb_telemetry(self, ans: AgentAnswer) -> str:
        s = self._call(ans, "get_telemetry")["stats"]
        if not s:
            return "Observed: no telemetry stored."
        return (f"Observed: {s['frames']} telemetry readings from {s['first']} to {s['last']}. Altitude "
                f"{s['altitude_m']['min']}-{s['altitude_m']['max']} m, battery {s['battery_pct']['min']}-"
                f"{s['battery_pct']['max']}%, zones {', '.join(s['zones'])}.")

    def _fb_frames(self, ans: AgentAnswer, label: str, color: str | None) -> str:
        frames = self._call(ans, "search_frames_by_object", object_type=label, color=color)["frames"]["items"]
        if not frames:
            return f"Observed: no frames with a {label}."
        return f"Observed: {len(frames)} frames with a {label}:\n\n" + "\n".join(
            f"- {f['ts']} frame {f['frame_id']} ({f['zone']}): {f['description']}" for f in frames)

    def _fb_summary(self, ans: AgentAnswer) -> str:
        s = self._call(ans, "get_monitoring_summary")
        text = f"Observed: {self._summary_sentence(s)}"
        if s["top_alerts"]:
            text += "\n\nMost serious alerts:\n" + "\n".join(self._alert_lines(s["top_alerts"]))
        return text

    # ======================================================================================
    # One-sentence summary
    # ======================================================================================

    @staticmethod
    def _summary_sentence(s: dict) -> str:
        sev = s["alerts_by_severity"]
        parts = [f"{s['frames']} frames from {s['first_frame']} to {s['last_frame']} across {len(s['zones'])} zones"]
        for v in s["repeat_vehicles"]:
            if v["entries"] < config.REPEAT_VEHICLE_MIN_ENTRIES:
                continue  # one visit seen in two zones is not a repeat
            name = " ".join(str(x) for x in (v["attributes"].get("color"), v["attributes"].get("make"),
                                              v["attributes"].get("model")) if x)
            parts.append(f"a {name} {v['object']} entered {v['entries']} times and left {v['exits']} times")
        for e in s["loitering_events"]:
            parts.append(f"a person loitered at {e['zone']} for {e['duration_s'] // 60} min ({e['start_dt']} to {e['end_dt']})")
        total = sum(sev.values())
        parts.append(f"{total} alerts were raised ({sev['CRITICAL']} critical, {sev['HIGH']} high)")
        return "The drone indexed " + "; ".join(parts) + "."

    def summarize_day(self) -> AgentAnswer:
        """One-sentence summary of the session. LLM rewrites the deterministic facts if available."""
        ans = AgentAnswer("summarize the session in one sentence", "", "fallback")
        s = self._call(ans, "get_monitoring_summary")
        fallback = self._summary_sentence(s)
        if not self.llm.available:
            ans.answer = fallback
            return ans
        try:
            text = self.llm.complete(
                "Write ONE plain sentence (max 45 words) summarising this drone surveillance session. Use only "
                f"these facts, keep times and counts exact, no speculation:\n{json.dumps(s, default=str)}",
                system="You summarise security data precisely.")
        except LLMError as exc:
            ans.answer, ans.warnings = fallback, [f"LLM request failed ({exc}); used rule-based summary."]
            return ans
        warnings = self._unverified(text, ans.evidence)
        if not text or warnings or len(text) > 400:
            ans.answer = fallback
            ans.warnings.append("LLM summary failed validation; used rule-based summary.")
        else:
            ans.answer, ans.mode = text, "llm"
        return ans


def main() -> None:
    """Ask from the terminal: python -m modules.agent "What happened near the main gate?" (no args = chat loop)."""
    import sys

    with Database(config.DB_PATH) as db:
        db.init_schema()
        if not db.sessions():
            from modules.pipeline import run_scenario
            run_scenario(config.SCENARIO_DIR / "aerosentinel_day.json", db)
        agent = SecurityAgent(db)
        print(f"Session {agent.session_id} | mode: {'LLM ' + agent.llm.provider if agent.llm.available else 'rule-based fallback'}")
        questions = [" ".join(sys.argv[1:])] if len(sys.argv) > 1 else iter(lambda: input("\nask> ").strip(), "")
        for q in questions:
            r = agent.ask(q)
            print(f"\n[{r.mode}] tools: {', '.join(c['name'] for c in r.tool_calls) or '-'}\n{r.answer}")
            for w in r.warnings:
                print(f"  ! {w}")


if __name__ == "__main__":
    main()
