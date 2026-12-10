"""Builds the AeroSentinel simulated video-frame dataset (one coherent day, 5 patrol missions).

Run from the project root:  python data/build_dataset.py
Output: data/scenarios/aerosentinel_day.json  (same output every run: fixed seed, no clock reads)

`objects` in each frame is the GROUND TRUTH of what is in the scene. The detector only sees
`description`; tests compare its output against `objects` to measure detection quality.
"""
from __future__ import annotations

import json
import sys
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from modules.models import Frame  # noqa: E402
from modules.telemetry import TelemetryConfig, TelemetrySimulator  # noqa: E402

OUTPUT_PATH = config.SCENARIO_DIR / "aerosentinel_day.json"
START_DATE = "2026-12-09"
SEED = 2026


def obj(label: str, activity: str, color: str | None = None, make: str | None = None,
        model: str | None = None) -> dict:
    return {"label": label, "color": color, "make": make, "model": model, "activity": activity}


TRUCK = dict(color="blue", make="Ford", model="F150")

# Each mission: (mission_id, name, start "YYYY-MM-DD HH:MM:SS", seconds between frames, scenes)
# Each scene:   (location, description, objects, frame activity, tags)
MISSIONS: list[tuple] = [
    ("M1", "Morning patrol", f"{START_DATE} 07:58:00", 60, [
        ("main_gate", "Main gate closed, property empty at dawn", [], "no_activity", ["empty"]),
        ("garage", "Garage door closed, no vehicles outside the garage", [], "no_activity", ["empty"]),
        ("parking", "Parking area empty", [], "no_activity", ["empty"]),
        ("restricted_zone", "Restricted zone fence intact, no activity", [], "no_activity", ["empty"]),
        ("main_gate", "Security guard in navy uniform opening the main gate",
         [obj("person", "opening_gate", "navy")], "gate_opened", ["people_enter"]),
        ("main_gate", "Blue Ford F150 pickup truck entering through the main gate",
         [obj("truck", "entering", **TRUCK)], "vehicle_entering", ["blue_truck", "vehicle_enter"]),
        ("garage", "Blue Ford F150 parking at the garage, driver stepping out",
         [obj("truck", "parked", **TRUCK), obj("person", "walking")], "vehicle_parked", ["blue_truck"]),
        ("parking", "Two employees walking from the parking area to the office",
         [obj("person", "walking"), obj("person", "walking")], "people_walking", ["people_enter"]),
    ]),
    ("M2", "Midday patrol", f"{START_DATE} 12:00:00", 60, [
        ("parking", "White delivery van entering the parking area",
         [obj("van", "entering", "white")], "vehicle_entering", ["vehicle_enter"]),
        ("parking", "White van parked in the parking area, driver unloading boxes",
         [obj("van", "parked", "white"), obj("person", "unloading")], "delivery", []),
        ("garage", "Blue Ford F150 still parked at the garage",
         [obj("truck", "parked", **TRUCK)], "vehicle_parked", ["blue_truck"]),
        ("main_gate", "Courier walking out through the main gate",
         [obj("person", "leaving")], "person_leaving", ["people_leave"]),
        ("parking", "White van leaving the parking area",
         [obj("van", "leaving", "white")], "vehicle_leaving", ["vehicle_leave"]),
        ("main_gate", "Blue Ford F150 leaving through the main gate",
         [obj("truck", "leaving", **TRUCK)], "vehicle_leaving", ["blue_truck", "vehicle_leave"]),
    ]),
    ("M3", "Afternoon patrol", f"{START_DATE} 15:30:00", 60, [
        ("main_gate", "Main gate open, no activity", [], "no_activity", ["empty"]),
        ("main_gate", "Blue Ford F150 entering through the main gate again",
         [obj("truck", "entering", **TRUCK)], "vehicle_entering", ["blue_truck", "vehicle_enter"]),
        ("parking", "Blue Ford F150 parked in the parking area",
         [obj("truck", "parked", **TRUCK)], "vehicle_parked", ["blue_truck"]),
        ("restricted_zone", "Maintenance worker in yellow hi-vis vest inspecting the restricted zone fence",
         [obj("person", "inspecting", "yellow")], "maintenance", ["restricted_activity"]),
        ("restricted_zone", "Maintenance worker in yellow hi-vis vest leaving the restricted zone",
         [obj("person", "leaving", "yellow")], "person_leaving", ["restricted_activity", "people_leave"]),
        ("garage", "Garage area clear", [], "no_activity", ["empty"]),
    ]),
    ("M4", "Evening patrol", f"{START_DATE} 19:00:00", 60, [
        ("parking", "Two employees walking to their cars in the parking area",
         [obj("person", "walking"), obj("person", "walking")], "people_walking", ["people_leave"]),
        ("parking", "Silver sedan leaving the parking area",
         [obj("car", "leaving", "silver")], "vehicle_leaving", ["vehicle_leave"]),
        ("main_gate", "Silver sedan exiting through the main gate",
         [obj("car", "leaving", "silver")], "vehicle_leaving", ["vehicle_leave"]),
        ("main_gate", "Security guard in navy uniform closing the main gate",
         [obj("person", "closing_gate", "navy")], "gate_closed", ["people_leave"]),
        ("parking", "Parking area quiet, blue Ford F150 parked for the night",
         [obj("truck", "parked", **TRUCK)], "vehicle_parked", ["blue_truck"]),
    ]),
    # Night mission: the gate-loitering + intrusion event starts at 23:55 and continues past midnight.
    ("M5", "Night patrol", f"{START_DATE} 23:54:00", 60, [
        ("main_gate", "Main gate closed, area dark and empty", [], "no_activity", ["empty"]),
        ("main_gate", "Person in black hoodie approaching the main gate on foot",
         [obj("person", "approaching", "black")], "person_approaching", ["gate_person", "midnight_event"]),
        ("main_gate", "Person in black hoodie standing near the main gate",
         [obj("person", "standing", "black")], "loitering", ["gate_person", "midnight_event"]),
        ("main_gate", "Person in black hoodie still standing at the main gate, looking at the lock",
         [obj("person", "standing", "black")], "loitering", ["gate_person", "midnight_event"]),
        ("main_gate", "Person in black hoodie pacing outside the main gate",
         [obj("person", "pacing", "black")], "loitering", ["gate_person", "midnight_event"]),
        ("main_gate", "Person in black hoodie at the main gate, using a phone",
         [obj("person", "standing", "black")], "loitering", ["gate_person", "midnight_event"]),
        ("main_gate", "Person in black hoodie still loitering at the main gate after midnight",
         [obj("person", "standing", "black")], "loitering", ["gate_person", "midnight_event"]),
        ("main_gate", "Person in black hoodie loitering at the main gate",
         [obj("person", "standing", "black")], "loitering", ["gate_person", "midnight_event"]),
        ("restricted_zone", "Person in black hoodie walking along the restricted zone fence",
         [obj("person", "walking", "black")], "suspicious_movement", ["restricted_activity", "midnight_event"]),
        ("restricted_zone", "Person in black hoodie climbing the restricted zone fence",
         [obj("person", "climbing", "black")], "intrusion", ["restricted_activity", "midnight_event"]),
        ("restricted_zone", "Person in black hoodie inside the restricted zone near the storage shed",
         [obj("person", "intruding", "black")], "intrusion", ["restricted_activity", "midnight_event"]),
        ("parking", "Blue Ford F150 moving in the parking area with headlights off",
         [obj("truck", "moving", **TRUCK)], "vehicle_moving", ["blue_truck", "midnight_event"]),
        ("main_gate", "Blue Ford F150 leaving through the main gate with headlights off",
         [obj("truck", "leaving", **TRUCK)], "vehicle_leaving", ["blue_truck", "vehicle_leave", "midnight_event"]),
        ("restricted_zone", "Restricted zone clear, storage shed door left open", [], "door_open",
         ["restricted_activity"]),
        ("main_gate", "Main gate area empty", [], "no_activity", ["empty"]),
        ("garage", "Garage area dark and empty", [], "no_activity", ["empty"]),
    ]),
]


def is_night(hour: int) -> bool:
    return hour >= config.NIGHT_START_HOUR or hour < config.NIGHT_END_HOUR


def build() -> dict:
    frames: list[dict] = []
    for mission_id, name, start, step, scenes in MISSIONS:
        t0 = datetime.strptime(start, "%Y-%m-%d %H:%M:%S")
        for i, (location, description, objects, activity, tags) in enumerate(scenes):
            t = t0 + timedelta(seconds=i * step)
            frames.append({
                "frame_id": len(frames) + 1,
                "ts": t.strftime("%H:%M:%S"),
                "datetime": t.isoformat(),
                "mission_id": mission_id,
                "mission_name": name,
                "time_of_day": "night" if is_night(t.hour) else "day",
                "location": location,
                "description": description,
                "objects": objects,
                "activity": activity,
                "tags": tags,
            })

    sim = TelemetrySimulator(TelemetryConfig(seed=SEED))
    frame_objs = [Frame(frame_id=f["frame_id"], ts=f["ts"], description=f["description"]) for f in frames]
    telemetry = sim.for_frames(frame_objs, zones=[f["location"] for f in frames])
    for f in frames:
        tele = asdict(telemetry[f["frame_id"]])
        tele.pop("frame_id")
        f["telemetry"] = tele

    return {
        "name": "aerosentinel_day",
        "description": "One day at a monitored property: 5 patrol missions, including a gate-loitering "
                       "and restricted-zone intrusion event that starts before midnight and ends after it.",
        "seed": SEED,
        "start_date": START_DATE,
        "zones": config.ZONES,
        "frame_count": len(frames),
        "frames": frames,
    }


def main() -> None:
    dataset = build()
    OUTPUT_PATH.write_text(json.dumps(dataset, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {dataset['frame_count']} frames to {OUTPUT_PATH}")


if __name__ == "__main__":
    main()
