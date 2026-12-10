"""[4] Event extraction helpers: identity signatures, motion from boxes, activity classification.

An Event = one object continuously present in one zone across consecutive frames.
The ContextManager (context.py) decides when events open, extend and close; this module holds
the pure rules it uses, so they can be tested on their own.
"""
from __future__ import annotations

import math

import config
from modules.models import Action, Activity, Detection, Event, IdentityEvidence

VEHICLE_LABELS = {"car", "truck", "van", "bus", "motorcycle", "bicycle"}


def identity_signature(det: Detection) -> tuple[str, IdentityEvidence]:
    """Key used to decide whether two sightings are the same object, and how strong that claim is."""
    a = det.attributes
    color = (a.get("color") or "").lower()
    if det.track_id is not None:
        return f"{det.label}|trk{det.track_id}", IdentityEvidence.TRACKER_ID
    if a.get("make") and a.get("model"):
        return f"{det.label}|{color}|{a['make']}|{a['model']}".lower(), IdentityEvidence.STATED_MAKE_MODEL
    if color:
        return f"{det.label}|{color}", IdentityEvidence.APPEARANCE
    return f"{det.label}|?", IdentityEvidence.NONE


def can_link_across_events(evidence: IdentityEvidence) -> bool:
    """Label-only sightings ('a person') are never assumed to be the same object later on."""
    return evidence != IdentityEvidence.NONE


def action_from_text(det: Detection) -> Action | None:
    value = det.attributes.get("action")
    return Action(value) if value else None


def action_from_boxes(prev: tuple[int, int, int, int] | None, cur: tuple[int, int, int, int] | None,
                      frame_shape: tuple[int, ...] | None) -> Action | None:
    """Video mode: box centre barely moved -> stationary, else moving. None if not enough data.

    Caveat: the drone camera itself drifts while hovering, so this is a rough cue, not proof.
    """
    if prev is None or cur is None or not frame_shape:
        return None
    h, w = frame_shape[:2]
    px, py = (prev[0] + prev[2]) / 2, (prev[1] + prev[3]) / 2
    cx, cy = (cur[0] + cur[2]) / 2, (cur[1] + cur[3]) / 2
    shift = math.hypot(cx - px, cy - py) / math.hypot(w, h)
    return Action.STATIONARY if shift < config.STATIONARY_MAX_SHIFT else Action.MOVING


def is_night_abs(abs_s: int) -> bool:
    hour = (abs_s % 86400) // 3600
    return hour >= config.NIGHT_START_HOUR or hour < config.NIGHT_END_HOUR


def classify_activity(event: Event) -> Activity:
    """Summarise what the object did over the whole event, using only observed actions and timing."""
    acts = set(event.actions)
    if "entering" in acts and "leaving" in acts:
        return Activity.PASSING_THROUGH
    if "entering" in acts:
        return Activity.ENTERING
    if "leaving" in acts:
        return Activity.LEAVING
    if (event.label == "person" and len(event.observations) >= config.LOITER_MIN_FRAMES
            and event.duration_s >= config.LOITER_MIN_DURATION_S):
        return Activity.LOITERING
    if acts and acts <= {"stationary"}:
        return Activity.PARKED if event.label in VEHICLE_LABELS else Activity.STATIONARY
    if acts & {"moving", "approaching"}:
        return Activity.MOVING
    return Activity.PRESENT
