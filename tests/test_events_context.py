"""Event grouping, closure, repeated appearances, timestamps and telemetry association."""
import pytest

import config
from modules.context import ContextManager, SessionClock
from modules.events import action_from_boxes, classify_activity, identity_signature
from modules.models import Action, Activity, Detection, Frame, IdentityEvidence, Telemetry
from modules.pipeline import analyse_scenario

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"


def det(label, color=None, action=None, make=None, model=None, bbox=None, track_id=None):
    attrs = {"color": color, "action": action}
    if make:
        attrs.update(make=make, model=model)
    return Detection(frame_id=0, label=label, attributes=attrs, bbox=bbox, track_id=track_id)


def tele(ts, zone, battery=90.0):
    return Telemetry(ts=ts, lat=22.25, lon=84.90, altitude=45.0, speed=0.1, heading=0.0, battery=battery, zone=zone)


class Session:
    """Feeds frames into a ContextManager with auto frame ids."""

    def __init__(self, **kw):
        self.ctx = ContextManager(session_date="2026-12-09", **kw)
        self.fid = 0

    def frame(self, ts, zone, *dets, image=None):
        self.fid += 1
        return self.ctx.process_frame(Frame(self.fid, ts, image=image), tele(ts, zone), list(dets))


TRUCK = dict(color="blue", make="Ford", model="F150")


# --- Grouping / no duplicates -------------------------------------------------------------

def test_consecutive_detections_form_one_event():
    s = Session()
    for ts in ["10:00:00", "10:01:00", "10:02:00"]:
        s.frame(ts, "garage", det("truck", action="stationary", **TRUCK))
    assert len(s.ctx.events) == 1
    e = s.ctx.events[1]
    assert e.frame_ids == [1, 2, 3] and e.activity == Activity.PARKED


def test_night_person_at_gate_is_one_loitering_event():
    s = Session()
    for ts in ["23:30:00", "23:31:00", "23:32:00", "23:33:00"]:
        s.frame(ts, "main_gate", det("person", "black", "stationary"))
    s.ctx.finalize()
    assert len(s.ctx.events) == 1
    e = s.ctx.events[1]
    assert e.activity == Activity.LOITERING and e.duration_s == 180 and e.time_of_day == "night"


def test_short_stay_is_not_loitering():
    s = Session()
    s.frame("23:30:00", "main_gate", det("person", "black", "stationary"))
    s.frame("23:31:00", "main_gate", det("person", "black", "stationary"))
    assert s.ctx.events[1].activity == Activity.STATIONARY


def test_two_unlabelled_people_stay_two_events():
    s = Session()
    for ts in ["09:00:00", "09:01:00"]:
        s.frame(ts, "parking", det("person", action="moving"), det("person", action="moving"))
    assert len(s.ctx.events) == 2
    assert all(len(e.frame_ids) == 2 for e in s.ctx.events.values())


@pytest.mark.parametrize("actions, expected", [
    (["entering", "stationary"], Activity.ENTERING),
    (["stationary", "leaving"], Activity.LEAVING),
    (["entering", "leaving"], Activity.PASSING_THROUGH),
    (["moving", "approaching"], Activity.MOVING),
    ([None, None], Activity.PRESENT),
])
def test_activity_needs_observed_evidence(actions, expected):
    s = Session()
    for i, a in enumerate(actions):
        s.frame(f"10:0{i}:00", "main_gate", det("van", "white", a))
    assert classify_activity(s.ctx.events[1]) == expected


# --- Closure ------------------------------------------------------------------------------

def test_absent_while_drone_watches_zone_closes_event():
    s = Session()
    s.frame("10:00:00", "main_gate", det("person", "red", "stationary"))
    s.frame("10:01:00", "main_gate", det("person", "red", "stationary"))
    assert s.frame("10:01:30", "main_gate")["closed"] == []  # one empty frame: possible detector miss
    out = s.frame("10:02:00", "main_gate")
    e = s.ctx.events[1]
    assert out["closed"] == [e] and e.close_reason == "absent_in_view"
    assert e.end_ts == "10:01:00" and e.duration_s == 60  # ends at last sighting, not at closing time


def test_event_stays_open_while_drone_looks_elsewhere():
    s = Session()
    s.frame("10:00:00", "garage", det("truck", action="stationary", **TRUCK))
    s.frame("10:01:00", "parking")  # drone looking away: absence unknown
    assert s.ctx.events[1].status == "open"
    s.frame("10:02:00", "garage", det("truck", action="stationary", **TRUCK))
    assert len(s.ctx.events) == 1 and s.ctx.events[1].frame_ids == [1, 3]


def test_gap_timeout_closes_event():
    s = Session(max_gap_s=120)
    s.frame("10:00:00", "garage", det("truck", action="stationary", **TRUCK))
    s.frame("10:05:00", "parking")
    assert s.ctx.events[1].close_reason == "gap_timeout"


def test_zone_change_closes_and_reopens_on_same_track():
    s = Session()
    s.frame("08:03:00", "main_gate", det("truck", action="entering", **TRUCK))
    s.frame("08:04:00", "garage", det("truck", action="stationary", **TRUCK))
    first, second = s.ctx.events[1], s.ctx.events[2]
    assert first.close_reason == "zone_change" and first.activity == Activity.ENTERING
    assert second.zone == "garage" and second.track_id == first.track_id


def test_finalize_closes_everything():
    s = Session()
    s.frame("10:00:00", "garage", det("truck", **TRUCK))
    closed = s.ctx.finalize()
    assert closed[0].close_reason == "session_end" and not s.ctx.open_events


# --- Repeated appearances / identity evidence ---------------------------------------------

def test_stated_make_model_links_separate_visits():
    s = Session()
    for ts in ["08:00:00", "12:00:00", "15:00:00"]:
        s.frame(ts, "main_gate", det("truck", action="entering", **TRUCK))
    s.ctx.finalize()
    assert len(s.ctx.tracks) == 1
    track = s.ctx.tracks[1]
    assert track.identity_evidence == IdentityEvidence.STATED_MAKE_MODEL
    assert len(track.event_ids) == 3 and track.entry_count == 3
    assert s.ctx.repeat_vehicles() == [track]


def test_label_only_sightings_never_linked():
    s = Session()
    s.frame("08:00:00", "main_gate", det("person", action="moving"))
    s.frame("12:00:00", "main_gate", det("person", action="moving"))
    assert len(s.ctx.tracks) == 2  # no evidence they are the same person


def test_colour_only_link_is_flagged_as_appearance():
    s = Session()
    s.frame("08:00:00", "parking", det("car", "silver", "stationary"))
    s.frame("12:00:00", "parking", det("car", "silver", "leaving"))
    assert len(s.ctx.tracks) == 1
    assert s.ctx.tracks[1].identity_evidence == IdentityEvidence.APPEARANCE


def test_one_trip_seen_in_two_zones_counts_one_exit():
    s = Session()
    s.frame("19:01:00", "parking", det("car", "silver", "leaving"))
    s.frame("19:02:00", "main_gate", det("car", "silver", "leaving"))
    s.ctx.finalize()
    assert s.ctx.tracks[1].exit_count == 1 and len(s.ctx.events) == 2


def test_context_for_reports_history():
    s = Session()
    s.frame("08:00:00", "main_gate", det("truck", action="entering", **TRUCK))
    s.frame("12:00:00", "main_gate", det("truck", action="leaving", **TRUCK))
    s.frame("15:00:00", "main_gate", det("truck", action="entering", **TRUCK))
    c = s.ctx.context_for(s.ctx.events[3])
    assert c["previous_sightings"] == 2 and c["previous_entries"] == 1


# --- Timestamps and midnight --------------------------------------------------------------

def test_event_across_midnight():
    s = Session()
    for ts in ["23:58:00", "23:59:00", "00:00:00", "00:01:00", "00:02:00"]:
        s.frame(ts, "main_gate", det("person", "black", "stationary"))
    e = s.ctx.events[1]
    assert e.duration_s == 240 and e.activity == Activity.LOITERING
    assert e.start_dt == "2026-12-09T23:58:00" and e.end_dt == "2026-12-10T00:02:00"


def test_gap_timeout_across_midnight():
    s = Session(max_gap_s=120)
    s.frame("23:59:00", "garage", det("truck", **TRUCK))
    s.frame("00:05:00", "parking")
    assert s.ctx.events[1].close_reason == "gap_timeout"


def test_session_clock_wraps_and_rejects_out_of_order():
    c = SessionClock()
    assert [c.to_abs(t) for t in ["23:59:50", "00:00:10", "00:00:10"]] == [86390, 86410, 86410]
    with pytest.raises(ValueError):
        c.to_abs("00:00:05")


def test_daytime_event_labelled_day():
    s = Session()
    s.frame("12:00:00", "parking", det("van", "white", "stationary"))
    assert s.ctx.events[1].time_of_day == "day"


# --- Telemetry association ----------------------------------------------------------------

def test_event_uses_telemetry_zone_and_drone_state():
    s = Session()
    s.ctx.process_frame(Frame(1, "10:00:00"), tele("10:00:00", "garage", battery=80), [det("truck", **TRUCK)])
    s.ctx.process_frame(Frame(2, "10:01:00"), tele("10:01:00", "garage", battery=79), [det("truck", **TRUCK)])
    d = s.ctx.events[1].to_dict()
    assert d["zone"] == "garage"
    assert d["drone"]["start"]["battery"] == 80 and d["drone"]["end"]["battery"] == 79


# --- Video mode motion cue ----------------------------------------------------------------

def test_motion_from_boxes():
    shape = (480, 640, 3)
    assert action_from_boxes((100, 100, 200, 200), (105, 102, 205, 202), shape) == Action.STATIONARY
    assert action_from_boxes((100, 100, 200, 200), (400, 300, 500, 400), shape) == Action.MOVING
    assert action_from_boxes(None, (1, 1, 2, 2), shape) is None


def test_tracker_id_used_as_identity_in_video_mode():
    import numpy as np

    s = Session()
    img = np.zeros((480, 640, 3), np.uint8)
    s.frame("10:00:00", "main_gate", det("person", bbox=(100, 100, 150, 250), track_id=7), image=img)
    s.frame("10:00:01", "main_gate", det("person", bbox=(102, 100, 152, 250), track_id=7), image=img)
    e = s.ctx.events[1]
    assert identity_signature(det("person", track_id=7))[1] == IdentityEvidence.TRACKER_ID
    assert e.actions == ["stationary"] and len(e.frame_ids) == 2


# --- Full dataset -------------------------------------------------------------------------

@pytest.fixture(scope="module")
def day():
    return analyse_scenario(DATASET)


def test_dataset_has_exactly_one_loitering_event(day):
    loiter = [e for e in day.events.values() if e.activity == Activity.LOITERING]
    assert len(loiter) == 1
    e = loiter[0]
    assert (e.zone, e.label, e.time_of_day) == ("main_gate", "person", "night")
    assert e.frame_ids == list(range(27, 34)) and e.duration_s == 360
    assert e.start_dt == "2026-12-09T23:55:00" and e.end_dt == "2026-12-10T00:01:00"


def test_dataset_blue_truck_history(day):
    truck = next(t for t in day.tracks.values() if t.signature == "truck|blue|ford|f150")
    assert truck.entry_count == 2 and truck.exit_count == 2
    assert set(truck.zones_visited) == {"main_gate", "garage", "parking"}
    assert truck in day.repeat_vehicles()


def test_dataset_intruder_linked_from_gate_to_restricted_zone(day):
    hoodie = next(t for t in day.tracks.values() if t.signature == "person|black")
    assert hoodie.zones_visited == ["main_gate", "restricted_zone"]
    assert hoodie.identity_evidence == IdentityEvidence.APPEARANCE


def test_dataset_no_frame_counted_twice_for_same_track(day):
    seen = set()
    for e in day.events.values():
        for fid in e.frame_ids:
            assert (e.track_id, fid) not in seen
            seen.add((e.track_id, fid))


def test_dataset_all_events_closed(day):
    assert not day.open_events and all(e.status == "closed" for e in day.events.values())
