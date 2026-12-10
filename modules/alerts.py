"""[6] Alert generation: deterministic rules over events, tracks and telemetry.

No LLM here. Same input always gives the same alerts. An LLM may later rephrase an
explanation for the dashboard, but it never decides whether an alert exists or its severity.

Duplicate control:
  * event rules fire at most once per (rule, event);
  * repeated_vehicle fires once per track;
  * night_vehicle_movement fires once per track within its correlation window
    (one trip seen in two zones = one alert);
  * drone-health rules fire once per episode and re-arm when the value is back to normal.
"""
from __future__ import annotations

import copy
from datetime import date, datetime, timedelta
from typing import Any

import config
from modules.context import ContextManager
from modules.events import is_night_abs
from modules.logger import get_logger
from modules.models import Activity, Alert, Event, IdentityEvidence, Severity, Telemetry

log = get_logger(__name__)


def _mins(seconds: int) -> str:
    return f"{seconds // 60} min {seconds % 60} s" if seconds % 60 else f"{seconds // 60} min"


def _describe(event: Event) -> str:
    """'person in black clothing', 'blue Ford F150 truck'. For people, colour is clothing only."""
    a = event.attributes
    if event.label == "person":
        return f"person in {a['color']} clothing" if a.get("color") else "person"
    words = " ".join(p for p in (a.get("color"), a.get("make"), a.get("model")) if p)
    return f"{words} {event.label}" if words else event.label


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


class AlertEngine:
    def __init__(self, rules: dict[str, dict] | None = None, session_date: str | date | None = None) -> None:
        self.rules = copy.deepcopy(rules if rules is not None else config.ALERT_RULES)
        self.session_date = date.fromisoformat(session_date) if isinstance(session_date, str) else session_date
        self.alerts: list[Alert] = []
        self._fired: set[tuple] = set()
        self._episode: dict[str, str | None] = {"altitude": None, "battery": None}
        self._last_battery: float | None = None

    # --- public -------------------------------------------------------------------------

    def evaluate(self, frame_id: int | None, ts: str, abs_s: int, telemetry: Telemetry | None,
                 update: dict[str, list[Event]], ctx: ContextManager) -> list[Alert]:
        """Run every enabled rule for one frame. Returns only the alerts that are new."""
        before = len(self.alerts)
        live = update.get("opened", []) + update.get("extended", [])
        for event in live:
            self._night_gate_loitering(event, frame_id, ts, abs_s)
            self._restricted_zone_entry(event, frame_id, ts, abs_s)
            self._night_vehicle_movement(event, frame_id, ts, abs_s)
        for event in update.get("closed", []):
            self._repeated_vehicle(event, ctx, frame_id, ts, abs_s)
        if telemetry is not None:
            self._unsafe_altitude(telemetry, frame_id, ts, abs_s)
            self._low_battery(telemetry, frame_id, ts, abs_s)
        return self.alerts[before:]

    # --- helpers ------------------------------------------------------------------------

    def _rule(self, name: str) -> dict[str, Any] | None:
        rule = self.rules.get(name)
        return rule if rule and rule.get("enabled", True) else None

    def _iso(self, abs_s: int) -> str | None:
        if not self.session_date:
            return None
        return (datetime.combine(self.session_date, datetime.min.time()) + timedelta(seconds=abs_s)).isoformat()

    def _raise(self, key: tuple, *, category: str, severity: str, location: str, event: Event | None,
               frame_id: int | None, ts: str, abs_s: int, title: str, explanation: str, action: str,
               evidence: dict[str, Any]) -> Alert | None:
        if key in self._fired:
            return None
        self._fired.add(key)
        alert = Alert(
            alert_id=len(self.alerts) + 1, ts=ts, dt=self._iso(abs_s), category=category,
            severity=Severity(severity), location=location,
            event_id=event.event_id if event else None, track_id=event.track_id if event else None,
            frame_id=frame_id, title=title, explanation=explanation, recommended_action=action,
            evidence={**evidence, "abs_s": abs_s},
        )
        self.alerts.append(alert)
        log.info("ALERT %s %s at %s %s: %s", alert.severity.value, category, location, ts, title)
        return alert

    def _recent_duplicate(self, category: str, event: Event, severity: str, abs_s: int) -> bool:
        """Same alert for the same object (or, without identity evidence, same label at the same place)
        within ALERT_REPEAT_WINDOW_S counts as a duplicate, unless the new one is more severe."""
        window = config.ALERT_REPEAT_WINDOW_S
        for a in reversed(self.alerts):
            if abs_s - a.evidence["abs_s"] > window:
                break
            if a.category != category or a.location != event.zone:
                continue
            same = (a.track_id == event.track_id) or (
                event.identity_evidence == IdentityEvidence.NONE and a.evidence.get("label") == event.label)
            if same and Severity(severity).rank <= a.severity.rank:
                return True
        return False

    def _track_alerts(self, track_id: int, categories: set[str]) -> list[Alert]:
        return [a for a in self.alerts if a.track_id == track_id and a.category in categories]

    # --- rule 1: night loitering at the gate --------------------------------------------

    def _night_gate_loitering(self, event: Event, frame_id, ts, abs_s) -> None:
        rule = self._rule("night_gate_loitering")
        if not rule or event.label not in rule["labels"] or event.zone not in rule["zones"]:
            return
        night_obs = [o for o in event.observations if is_night_abs(o.abs_s)]
        if len(night_obs) < rule["min_frames"]:
            return
        stay = night_obs[-1].abs_s - night_obs[0].abs_s
        if stay < rule["min_duration_s"]:
            return
        if ("night_gate_loitering", event.event_id) not in self._fired and \
                self._recent_duplicate("night_gate_loitering", event, rule["severity"], abs_s):
            self._fired.add(("night_gate_loitering", event.event_id))
            return
        who = _describe(event)
        self._raise(
            ("night_gate_loitering", event.event_id), category="night_gate_loitering",
            severity=rule["severity"], location=event.zone, event=event, frame_id=frame_id, ts=ts, abs_s=abs_s,
            title=f"Person loitering at {event.zone.replace('_', ' ')} at night",
            explanation=(f"A {who} has stayed at {event.zone} for {_mins(stay)} across {len(night_obs)} "
                         f"frames ({night_obs[0].ts}-{night_obs[-1].ts}) during night hours. Rule: at night, "
                         f"a person in {', '.join(rule['zones'])} for at least {_mins(rule['min_duration_s'])} "
                         f"and {rule['min_frames']} frames."),
            action=("Send a guard to the main gate, keep the drone watching the gate, check the gate lock, "
                    "and save the footage from this event."),
            evidence={"stay_s": stay, "frames": len(night_obs), "min_duration_s": rule["min_duration_s"],
                      "min_frames": rule["min_frames"], "event_start": night_obs[0].ts, "label": event.label},
        )

    # --- rule 2: restricted zone entry --------------------------------------------------

    def _restricted_zone_entry(self, event: Event, frame_id, ts, abs_s) -> None:
        rule = self._rule("restricted_zone_entry")
        if not rule or event.label not in rule["labels"] or event.zone not in rule["zones"]:
            return
        start, end = rule["work_hours"]
        hour = (event.start_s % 86400) // 3600
        in_hours = start <= hour < end
        prior = self._track_alerts(event.track_id, {"night_gate_loitering"})
        who = _describe(event)
        if prior and event.identity_evidence != IdentityEvidence.NONE:
            severity = rule["severity_after_prior_alert"]
            why = (f"The same {who} (linked by {event.identity_evidence.value}) triggered alert "
                   f"#{prior[0].alert_id} ({prior[0].category}) at {prior[0].ts} before entering.")
            action = ("Treat as an active intrusion: send security to the restricted zone now, notify the "
                      "property owner, keep the drone on the intruder, and consider calling the police.")
        elif in_hours:
            severity = rule["severity_work_hours"]
            why = f"Entry happened during working hours ({start:02d}:00-{end:02d}:00), likely staff."
            action = "Confirm the person is authorised staff (work order or sign-in log). No dispatch needed if confirmed."
        else:
            severity = rule["severity_after_hours"]
            why = f"Entry happened outside working hours ({start:02d}:00-{end:02d}:00)."
            action = "Send security to check the restricted zone and keep the drone on the person."
        if ("restricted_zone_entry", event.event_id) in self._fired:
            return
        if self._recent_duplicate("restricted_zone_entry", event, severity, abs_s):
            self._fired.add(("restricted_zone_entry", event.event_id))  # same intruder re-entering view
            return
        if event.label != "person":
            action = action.replace("keep the drone on the person", "keep the drone on the vehicle")
        self._raise(
            ("restricted_zone_entry", event.event_id), category="restricted_zone_entry", severity=severity,
            location=event.zone, event=event, frame_id=frame_id, ts=ts, abs_s=abs_s,
            title=f"{event.label.capitalize()} in {event.zone.replace('_', ' ')}",
            explanation=f"A {who} was seen in {event.zone} at {event.start_ts}. {why}",
            action=action,
            evidence={"label": event.label, "in_work_hours": in_hours, "work_hours": list(rule["work_hours"]),
                      "prior_alert_ids": [a.alert_id for a in prior],
                      "identity_evidence": event.identity_evidence.value},
        )

    # --- rule 3: repeated vehicle -------------------------------------------------------

    def _repeated_vehicle(self, event: Event, ctx: ContextManager, frame_id, ts, abs_s) -> None:
        rule = self._rule("repeated_vehicle")
        if not rule or event.activity not in (Activity.ENTERING, Activity.PASSING_THROUGH):
            return
        track = ctx.tracks[event.track_id]
        if track not in ctx.repeat_vehicles() or track.entry_count < rule["min_entries"]:
            return
        strong = track.identity_evidence in (IdentityEvidence.STATED_MAKE_MODEL, IdentityEvidence.TRACKER_ID)
        entries = [e for e in ctx.track_history(track.track_id)
                   if e.activity in (Activity.ENTERING, Activity.PASSING_THROUGH)]
        times = ", ".join(e.start_ts for e in entries)
        caveat = "" if strong else " Match is by colour only, so these may be different vehicles."
        self._raise(
            ("repeated_vehicle", track.track_id), category="repeated_vehicle",
            severity=rule["severity"] if strong else rule["severity_appearance_only"],
            location=event.zone, event=event, frame_id=frame_id, ts=ts, abs_s=abs_s,
            title=f"{_cap(_describe(event))} entered {track.entry_count} times",
            explanation=(f"The {_describe(event)} has entered {track.entry_count} times this session "
                         f"(at {times}), seen in {len(track.event_ids)} events across "
                         f"{', '.join(track.zones_visited)}. Rule: {rule['min_entries']}+ entries by the same "
                         f"vehicle (identity: {track.identity_evidence.value}).{caveat}"),
            action="Check whether this vehicle is expected (staff, delivery, contractor); add it to the known-vehicle list if so.",
            evidence={"entry_count": track.entry_count, "exit_count": track.exit_count,
                      "sightings": len(track.event_ids), "min_entries": rule["min_entries"],
                      "identity_evidence": track.identity_evidence.value},
        )

    # --- rule 5a: vehicle moving at night -----------------------------------------------

    def _night_vehicle_movement(self, event: Event, frame_id, ts, abs_s) -> None:
        rule = self._rule("night_vehicle_movement")
        if not rule or event.label not in rule["labels"]:
            return
        moving = [o for o in event.observations if o.action and o.action.value in rule["actions"]
                  and is_night_abs(o.abs_s)]
        if not moving:
            return
        window = rule["correlation_window_s"]
        recent_same = [a for a in self._track_alerts(event.track_id, {"night_vehicle_movement"})
                       if abs_s - a.evidence["abs_s"] <= window]
        if recent_same:
            return  # same trip already alerted (e.g. seen in parking, then at the gate)
        related = [a for a in self.alerts if a.category in ("night_gate_loitering", "restricted_zone_entry")
                   and a.severity.rank >= Severity.HIGH.rank and abs_s - a.evidence["abs_s"] <= window]
        who = _describe(event)
        if related:
            severity = rule["severity_correlated"]
            why = (f" This is {_mins(abs_s - related[-1].evidence['abs_s'])} after alert #{related[-1].alert_id} "
                   f"({related[-1].category} at {related[-1].location}), so the two may be connected.")
            action = ("Block or watch the main gate exit, record the vehicle leaving, and pass the vehicle "
                      "description and the intrusion alert to security/police together.")
        else:
            severity = rule["severity"]
            why = ""
            action = "Verify the vehicle movement with the property owner; keep the drone on the vehicle until it parks or leaves."
        self._raise(
            ("night_vehicle_movement", event.event_id), category="night_vehicle_movement", severity=severity,
            location=event.zone, event=event, frame_id=frame_id, ts=ts, abs_s=abs_s,
            title=f"{_cap(who)} {moving[0].action.value} at night",
            explanation=(f"The {who} was seen {moving[0].action.value} in {event.zone} at {moving[0].ts}, "
                         f"during night hours ({config.NIGHT_START_HOUR:02d}:00-{config.NIGHT_END_HOUR:02d}:00).{why}"),
            action=action,
            evidence={"action": moving[0].action.value, "related_alert_ids": [a.alert_id for a in related],
                      "correlation_window_s": window},
        )

    # --- rule 4: unsafe altitude (drone safety) -----------------------------------------

    def _unsafe_altitude(self, t: Telemetry, frame_id, ts, abs_s) -> None:
        rule = self._rule("unsafe_altitude")
        if not rule:
            return
        alt = t.altitude
        if rule["min_m"] <= alt <= rule["max_m"]:
            self._episode["altitude"] = None  # back to safe: re-arm
            return
        level = "CRITICAL" if alt < rule["critical_below_m"] else rule["severity"]
        if self._episode["altitude"] == level:
            return  # same unsafe episode, same level: no duplicate
        self._episode["altitude"] = level
        side = "below" if alt < rule["min_m"] else "above"
        self._raise(
            ("unsafe_altitude", abs_s, level), category="unsafe_altitude", severity=level, location=t.zone,
            event=None, frame_id=frame_id, ts=ts, abs_s=abs_s,
            title=f"Drone altitude {alt:.0f} m is {side} the safe range",
            explanation=(f"Telemetry shows {alt:.1f} m at {t.zone}; the safe range is {rule['min_m']:.0f}-"
                         f"{rule['max_m']:.0f} m" + (f", and below {rule['critical_below_m']:.0f} m is critical "
                                                       "(collision risk)." if level == "CRITICAL" else ".")),
            action=("Take manual control or trigger return-to-dock now." if level == "CRITICAL"
                    else "Command the drone back to patrol altitude and check for wind or sensor faults."),
            evidence={"altitude_m": alt, "min_m": rule["min_m"], "max_m": rule["max_m"],
                      "critical_below_m": rule["critical_below_m"]},
        )

    # --- rule 5b: low battery (drone safety) --------------------------------------------

    def _low_battery(self, t: Telemetry, frame_id, ts, abs_s) -> None:
        rule = self._rule("low_battery")
        if not rule:
            return
        if self._last_battery is not None and t.battery > self._last_battery:
            self._episode["battery"] = None  # recharged: new mission, re-arm
        self._last_battery = t.battery
        if t.battery >= rule["warn_pct"]:
            return
        level = "CRITICAL" if t.battery < rule["critical_pct"] else "HIGH"
        if self._episode["battery"] == level or (self._episode["battery"] == "CRITICAL" and level == "HIGH"):
            return
        self._episode["battery"] = level
        self._raise(
            ("low_battery", abs_s, level), category="low_battery", severity=level, location=t.zone,
            event=None, frame_id=frame_id, ts=ts, abs_s=abs_s,
            title=f"Drone battery at {t.battery:.0f}%",
            explanation=(f"Battery is {t.battery:.1f}% (warning below {rule['warn_pct']:.0f}%, critical below "
                         f"{rule['critical_pct']:.0f}%)."),
            action=("Return to dock immediately; area is uncovered until a recharge." if level == "CRITICAL"
                    else "Finish the current zone and return to dock to recharge."),
            evidence={"battery_pct": t.battery, "warn_pct": rule["warn_pct"], "critical_pct": rule["critical_pct"]},
        )

    # --- summaries ----------------------------------------------------------------------

    def summary(self) -> dict[str, Any]:
        return {
            "total": len(self.alerts),
            "by_severity": {s.value: sum(a.severity == s for a in self.alerts) for s in Severity},
            "by_category": {c: sum(a.category == c for a in self.alerts)
                            for c in sorted({a.category for a in self.alerts})},
        }
