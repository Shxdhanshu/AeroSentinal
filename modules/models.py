"""Shared data shapes passed between modules."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Action(str, Enum):
    """What one object is doing in one frame (only when the observation supports it)."""
    ENTERING = "entering"
    LEAVING = "leaving"
    APPROACHING = "approaching"
    STATIONARY = "stationary"
    MOVING = "moving"


class Activity(str, Enum):
    """What one object did over a whole event."""
    ENTERING = "entering"
    LEAVING = "leaving"
    PASSING_THROUGH = "passing_through"
    LOITERING = "loitering"
    PARKED = "parked"
    STATIONARY = "stationary"
    MOVING = "moving"
    PRESENT = "present"


class IdentityEvidence(str, Enum):
    """How confident we are that two sightings are the same real object."""
    STATED_MAKE_MODEL = "stated_make_model"
    TRACKER_ID = "tracker_id"
    APPEARANCE = "appearance"
    NONE = "none"


class Severity(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"

    @property
    def rank(self) -> int:
        return ["LOW", "MEDIUM", "HIGH", "CRITICAL"].index(self.value)


@dataclass
class Frame:
    frame_id: int
    ts: str
    description: str = ""
    image_path: str | None = None
    source: str = "simulated"
    frame_number: int | None = None
    video_time_s: float | None = None
    image: Any = field(default=None, repr=False, compare=False)


@dataclass
class Telemetry:
    ts: str
    lat: float
    lon: float
    altitude: float
    speed: float
    heading: float
    battery: float
    zone: str
    frame_id: int | None = None


@dataclass
class Detection:
    frame_id: int
    label: str
    attributes: dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    bbox: tuple[int, int, int, int] | None = None
    track_id: int | None = None


@dataclass
class Observation:
    """One sighting of one object in one frame, with where the drone was."""
    frame_id: int
    abs_s: int
    ts: str
    zone: str
    label: str
    action: Action | None
    confidence: float
    bbox: tuple[int, int, int, int] | None
    telemetry: Telemetry | None
    det_index: int | None = None


@dataclass
class Event:
    """Continuous presence of one object in one zone across consecutive frames."""
    event_id: int
    track_id: int
    label: str
    zone: str
    attributes: dict[str, Any]
    identity_evidence: IdentityEvidence
    observations: list[Observation] = field(default_factory=list, repr=False)
    status: str = "open"
    close_reason: str | None = None
    activity: Activity = Activity.PRESENT
    time_of_day: str = "day"
    start_dt: str | None = None
    end_dt: str | None = None

    @property
    def start_ts(self) -> str:
        return self.observations[0].ts

    @property
    def end_ts(self) -> str:
        return self.observations[-1].ts

    @property
    def start_s(self) -> int:
        return self.observations[0].abs_s

    @property
    def end_s(self) -> int:
        return self.observations[-1].abs_s

    @property
    def duration_s(self) -> int:
        return self.end_s - self.start_s

    @property
    def frame_ids(self) -> list[int]:
        return [o.frame_id for o in self.observations]

    @property
    def actions(self) -> list[str]:
        return [o.action.value for o in self.observations if o.action]

    def to_dict(self) -> dict[str, Any]:
        first, last = self.observations[0].telemetry, self.observations[-1].telemetry
        return {
            "event_id": self.event_id, "track_id": self.track_id, "label": self.label, "zone": self.zone,
            "activity": self.activity.value, "status": self.status, "close_reason": self.close_reason,
            "start_ts": self.start_ts, "end_ts": self.end_ts, "start_dt": self.start_dt, "end_dt": self.end_dt,
            "duration_s": self.duration_s, "frame_ids": self.frame_ids, "frame_count": len(self.observations),
            "actions": self.actions, "time_of_day": self.time_of_day, "attributes": self.attributes,
            "identity_evidence": self.identity_evidence.value,
            "drone": {
                "start": {"lat": first.lat, "lon": first.lon, "altitude": first.altitude, "battery": first.battery}
                if first else None,
                "end": {"lat": last.lat, "lon": last.lon, "altitude": last.altitude, "battery": last.battery}
                if last else None,
            },
        }


@dataclass
class Track:
    """Long-term memory of one object across the whole session (all its events)."""
    track_id: int
    label: str
    signature: str
    identity_evidence: IdentityEvidence
    attributes: dict[str, Any]
    first_seen_ts: str
    last_seen_ts: str
    first_seen_s: int
    last_seen_s: int
    event_ids: list[int] = field(default_factory=list)
    zones_visited: list[str] = field(default_factory=list)
    entry_count: int = 0
    exit_count: int = 0
    observed_frames: int = 0
    last_direction: str | None = field(default=None, repr=False)
    last_direction_s: int = field(default=0, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "track_id": self.track_id, "label": self.label, "signature": self.signature,
            "identity_evidence": self.identity_evidence.value, "attributes": self.attributes,
            "first_seen_ts": self.first_seen_ts, "last_seen_ts": self.last_seen_ts,
            "sightings": len(self.event_ids), "event_ids": self.event_ids, "zones_visited": self.zones_visited,
            "entry_count": self.entry_count, "exit_count": self.exit_count,
            "observed_frames": self.observed_frames,
        }


@dataclass
class Alert:
    alert_id: int
    ts: str
    dt: str | None
    category: str
    severity: Severity
    location: str
    event_id: int | None
    track_id: int | None
    frame_id: int | None
    title: str
    explanation: str
    recommended_action: str
    evidence: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = {k: getattr(self, k) for k in self.__dataclass_fields__}
        d["severity"] = self.severity.value
        return d
