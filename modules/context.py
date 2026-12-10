"""[5] Context management: turns per-frame detections into events and keeps session-long memory.

Per frame:
  1. Convert the frame time to a session clock that keeps counting past midnight.
  2. Close events whose object has been unseen for longer than EVENT_MAX_GAP_S.
  3. Match each detection to an open event (same identity signature, same zone) -> extend it.
     Same object seen in a new zone -> close the old event, open a new one on the same track.
     No match -> open a new event; reuse an existing track only if identity evidence allows.
  4. Open events in the zone the drone is looking at, but not seen for EVENT_ABSENT_FRAMES frames in a row
     -> closed (absent). One missed frame is treated as a detector dropout, not as the object leaving.
     Events in other zones stay open: the drone is not looking there, so absence is unknown.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

import config
from modules.events import (
    VEHICLE_LABELS, action_from_boxes, action_from_text, can_link_across_events, classify_activity,
    identity_signature, is_night_abs,
)
from modules.logger import get_logger
from modules.models import Activity, Detection, Event, Frame, Observation, Telemetry, Track
from modules.telemetry import parse_ts

log = get_logger(__name__)
DAY_S = 86400


class SessionClock:
    """HH:MM:SS -> seconds since midnight of day 0, adding a day each time the clock wraps."""

    def __init__(self) -> None:
        self.day = 0
        self.last: int | None = None

    def to_abs(self, ts: str) -> int:
        abs_s = self.day * DAY_S + parse_ts(ts)
        if self.last is not None and abs_s < self.last:
            if self.last - abs_s > DAY_S // 2:  # big backwards jump = midnight passed
                self.day += 1
                abs_s += DAY_S
            else:
                raise ValueError(f"Frame time {ts} is earlier than the previous frame; frames must be in order.")
        self.last = abs_s
        return abs_s


class ContextManager:
    def __init__(self, session_date: str | date | None = None, max_gap_s: int = config.EVENT_MAX_GAP_S,
                 absent_frames: int = config.EVENT_ABSENT_FRAMES) -> None:
        self.clock = SessionClock()
        self.max_gap_s = max_gap_s
        self.absent_frames = max(1, absent_frames)
        self._misses: dict[int, int] = {}  # event_id -> consecutive in-view frames without the object
        self.session_date = date.fromisoformat(session_date) if isinstance(session_date, str) else session_date
        self.events: dict[int, Event] = {}
        self.tracks: dict[int, Track] = {}
        self._open: list[Event] = []
        self._track_by_sig: dict[str, int] = {}
        self.frames_seen = 0

    # --- per-frame update ---------------------------------------------------------------

    def process_frame(self, frame: Frame, telemetry: Telemetry | None, detections: list[Detection]) -> dict[str, list[Event]]:
        """Update context with one frame. Returns the events opened, extended and closed by it."""
        abs_s = self.clock.to_abs(frame.ts)
        zone = telemetry.zone if telemetry else "unknown"
        self.frames_seen += 1
        opened: list[Event] = []
        extended: list[Event] = []
        closed = [self._close(e, "gap_timeout") for e in list(self._open) if abs_s - e.end_s > self.max_gap_s]

        matched: set[int] = set()
        for det_index, det in enumerate(detections):
            sig, evidence = identity_signature(det)
            candidates = [e for e in self._open if self._sig(e) == sig and e.event_id not in matched]
            same_zone = next((e for e in candidates if e.zone == zone), None)
            if same_zone:
                self._add_observation(same_zone, frame, telemetry, det, abs_s, zone, det_index)
                matched.add(same_zone.event_id)
                extended.append(same_zone)
                continue
            track_id = None
            moved = next((e for e in candidates if can_link_across_events(evidence)), None)
            if moved:  # same object, new zone
                closed.append(self._close(moved, "zone_change"))
                track_id = moved.track_id
            busy = {self.events[i].track_id for i in matched}  # tracks already seen in this frame
            event = self._open_event(frame, telemetry, det, abs_s, zone, sig, evidence, track_id, det_index, busy)
            matched.add(event.event_id)
            opened.append(event)

        for e in list(self._open):
            if e.event_id in matched:
                self._misses.pop(e.event_id, None)
            elif e.zone == zone:  # the drone is looking and the object is not there
                self._misses[e.event_id] = self._misses.get(e.event_id, 0) + 1
                if self._misses[e.event_id] >= self.absent_frames:  # tolerate single-frame detector misses
                    closed.append(self._close(e, "absent_in_view"))
        return {"opened": opened, "extended": extended, "closed": closed}

    def finalize(self) -> list[Event]:
        """Close everything still open at the end of the session."""
        return [self._close(e, "session_end") for e in list(self._open)]

    # --- internals ----------------------------------------------------------------------

    def _sig(self, event: Event) -> str:
        return self.tracks[event.track_id].signature

    def _iso(self, abs_s: int) -> str | None:
        if not self.session_date:
            return None
        return (datetime.combine(self.session_date, datetime.min.time()) + timedelta(seconds=abs_s)).isoformat()

    def _observation(self, frame: Frame, telemetry: Telemetry | None, det: Detection, abs_s: int, zone: str,
                     prev: Observation | None) -> Observation:
        action = action_from_text(det)
        if action is None and prev is not None:  # video mode: infer from box movement
            shape = getattr(frame.image, "shape", None)
            action = action_from_boxes(prev.bbox, det.bbox, shape)
        return Observation(frame.frame_id, abs_s, frame.ts, zone, det.label, action, det.confidence, det.bbox, telemetry)

    def _open_event(self, frame, telemetry, det, abs_s, zone, sig, evidence, track_id, det_index=None,
                    busy: set[int] | None = None) -> Event:
        if track_id is None and can_link_across_events(evidence):
            track_id = self._track_by_sig.get(sig)
            if track_id in (busy or set()):
                track_id = None  # same look, same frame: a second object, not the same one
        if track_id is None:
            track_id = len(self.tracks) + 1
            attrs = {k: v for k, v in det.attributes.items() if k in ("color", "make", "model")}
            self.tracks[track_id] = Track(track_id, det.label, sig, evidence, attrs, frame.ts, frame.ts, abs_s, abs_s)
            if can_link_across_events(evidence):
                self._track_by_sig[sig] = track_id
        track = self.tracks[track_id]
        event = Event(event_id=len(self.events) + 1, track_id=track_id, label=det.label, zone=zone,
                      attributes=dict(track.attributes), identity_evidence=evidence)
        self.events[event.event_id] = event
        self._open.append(event)
        track.event_ids.append(event.event_id)
        self._add_observation(event, frame, telemetry, det, abs_s, zone, det_index)
        return event

    def _add_observation(self, event: Event, frame, telemetry, det, abs_s, zone, det_index=None) -> None:
        prev = event.observations[-1] if event.observations else None
        obs = self._observation(frame, telemetry, det, abs_s, zone, prev)
        obs.det_index = det_index
        event.observations.append(obs)
        event.activity = classify_activity(event)  # provisional while open, so alerts can react live
        event.time_of_day = "night" if any(is_night_abs(o.abs_s) for o in event.observations) else "day"
        event.start_dt, event.end_dt = self._iso(event.start_s), self._iso(event.end_s)
        track = self.tracks[event.track_id]
        track.last_seen_ts, track.last_seen_s = frame.ts, abs_s
        track.observed_frames += 1
        if zone not in track.zones_visited:
            track.zones_visited.append(zone)

    def _close(self, event: Event, reason: str) -> Event:
        self._open.remove(event)
        self._misses.pop(event.event_id, None)
        event.status, event.close_reason = "closed", reason
        event.activity = classify_activity(event)
        track = self.tracks[event.track_id]
        if event.activity in (Activity.ENTERING, Activity.PASSING_THROUGH):
            self._count_direction(track, "in", event)
        if event.activity in (Activity.LEAVING, Activity.PASSING_THROUGH):
            self._count_direction(track, "out", event)
        log.debug("Closed event %s (%s %s in %s, %ss, %s)", event.event_id, event.label,
                  event.activity.value, event.zone, event.duration_s, reason)
        return event

    def _count_direction(self, track: Track, direction: str, event: Event) -> None:
        """One trip seen in two zones (leaving parking, then leaving via gate) counts once."""
        same_trip = (track.last_direction == direction
                     and event.start_s - track.last_direction_s <= self.max_gap_s)
        if not same_trip:
            if direction == "in":
                track.entry_count += 1
            else:
                track.exit_count += 1
        track.last_direction, track.last_direction_s = direction, event.end_s

    # --- history queries ----------------------------------------------------------------

    @property
    def open_events(self) -> list[Event]:
        return list(self._open)

    def track_history(self, track_id: int) -> list[Event]:
        return [self.events[i] for i in self.tracks[track_id].event_ids]

    def repeat_vehicles(self, min_sightings: int = 2) -> list[Track]:
        """Vehicles seen in several separate events, only where identity evidence allows linking."""
        return [t for t in self.tracks.values()
                if t.label in VEHICLE_LABELS and can_link_across_events(t.identity_evidence)
                and len(t.event_ids) >= min_sightings]

    def context_for(self, event: Event) -> dict[str, Any]:
        """What we already knew about this object before this event (used by alerts and the agent)."""
        track = self.tracks[event.track_id]
        earlier = [e for e in self.track_history(track.track_id) if e.event_id < event.event_id]
        return {
            "track_id": track.track_id,
            "identity_evidence": track.identity_evidence.value,
            "previous_sightings": len(earlier),
            "previous_entries": sum(e.activity in (Activity.ENTERING, Activity.PASSING_THROUGH) for e in earlier),
            "previous_zones": sorted({e.zone for e in earlier}),
            "first_seen_ts": track.first_seen_ts,
        }

    def summary(self) -> dict[str, Any]:
        events = list(self.events.values())
        return {
            "frames": self.frames_seen,
            "events": len(events),
            "tracks": len(self.tracks),
            "by_activity": {a.value: sum(e.activity == a for e in events) for a in Activity
                            if any(e.activity == a for e in events)},
            "repeat_vehicles": [t.to_dict() for t in self.repeat_vehicles()],
        }
