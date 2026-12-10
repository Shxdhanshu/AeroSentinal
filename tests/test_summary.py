"""Session summarisation: sections from stored evidence, timeline order, LLM checks, app tab."""
import json

import pytest

import config
from modules.database import Database
from modules.llm_client import LLMClient, LLMError
from modules.pipeline import run_scenario
from modules.summary import SessionSummarizer, to_markdown

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"


class FakeLLM:
    def __init__(self, text="", available=True):
        self.text, self._available = text, available

    @property
    def available(self):
        return self._available

    def why_unavailable(self):
        return None

    def complete(self, prompt, system=None):
        if isinstance(self.text, Exception):
            raise self.text
        return self.text


@pytest.fixture(scope="module")
def db(tmp_path_factory):
    d = Database(tmp_path_factory.mktemp("sum") / "s.db")
    d.init_schema()
    run_scenario(DATASET, d)
    yield d
    d.close()


@pytest.fixture(scope="module")
def report(db):
    return SessionSummarizer(db, llm=LLMClient(api_key="")).build()


# --- Sections -----------------------------------------------------------------------------

def test_period_and_missions(report):
    p = report.period
    assert (p["frames"], p["missions"], p["crosses_midnight"]) == (41, 5, True)
    assert p["start"] == "2026-12-09T07:58:00" and p["end"] == "2026-12-10T00:09:00"


def test_objects_section(report):
    o = report.objects
    assert o["detections_by_type"] == {"person": 21, "truck": 9, "van": 3, "car": 2}
    assert "blue Ford F150 truck" in o["identified_by_make_model"]
    assert o["empty_frames"] == 10


def test_vehicle_appearances(report):
    truck = report.vehicles[0]
    assert truck["vehicle"] == "blue Ford F150 truck" and truck["identity_evidence"] == "stated_make_model"
    assert truck["entries"] == ["08:03:00", "15:31:00"] and truck["exits"] == ["12:05:00", "00:06:00"]
    assert truck["night_movement"] and truck["alert_ids"] == [1, 5]


def test_trip_times_match_counts(report):
    for v in report.vehicles:
        assert len(v["entries"]) == v["entry_count"] and len(v["exits"]) == v["exit_count"], v


def test_human_activities_without_identification(report):
    people = report.people
    assert (people["person_events"], people["night_events"]) == (12, 2)
    hoodie = next(p for p in people["described_people"] if p["person"] == "person in black clothing")
    assert hoodie["zones"] == ["main_gate", "restricted_zone"] and hoodie["alert_ids"] == [3, 4]
    text = json.dumps(people).lower()
    assert "no one is identified" in text and not any(w in text for w in ("name", "identity:", "black person"))


def test_locations_ranked_by_risk(report):
    zones = [z["zone"] for z in report.locations]
    assert set(zones) == set(config.ZONES)
    assert report.locations[0]["highest_severity"] == "CRITICAL"
    garage = next(z for z in report.locations if z["zone"] == "garage")
    assert garage["alerts"] == 0 and garage["highest_severity"] is None


def test_suspicious_events_have_reasons_and_frames(report):
    s = {e["event_id"]: e for e in report.suspicious_events}
    assert set(s) == {22, 23, 24, 25}
    assert "loitering for 6 min" in s[22]["why"] and s[22]["frame_ids"] == list(range(27, 34))
    assert "restricted zone at night" in s[23]["why"]


def test_alerts_section_comes_from_rule_engine(report):
    a = report.alerts
    assert a["total"] == 5 and a["by_severity"]["CRITICAL"] == 2 and "no LLM" in a["source"]
    assert [i["severity"] for i in a["items"]] == ["CRITICAL", "CRITICAL", "HIGH", "MEDIUM", "LOW"]


def test_telemetry_observations(report):
    t = report.telemetry
    assert t["readings"] == 41 and t["altitude_always_safe"] and t["battery_pct"]["min"] == 88.0
    assert sum(t["coverage_by_zone"].values()) == 41 and t["drone_alerts"] == []


# --- Timeline -----------------------------------------------------------------------------

def test_timeline_is_chronological_across_midnight(report):
    dts = [i["dt"] for i in report.timeline]
    assert dts == sorted(dts) and dts[-1].startswith("2026-12-10")


def test_timeline_includes_every_alert_and_key_events(report):
    refs = [i["ref"] for i in report.timeline]
    assert all(f"alert #{n}" in refs for n in range(1, 6))
    assert "event 22" in refs and "event 2" in refs
    assert refs.index("event 22") < refs.index("alert #3") < refs.index("alert #4")


def test_timeline_skips_routine_parked_events(report):
    assert "event 3" not in [i["ref"] for i in report.timeline]  # truck parked at garage


# --- Executive summary --------------------------------------------------------------------

def test_deterministic_summary_covers_key_facts(report):
    s = report.executive_summary
    assert report.summary_mode == "deterministic" and "LLM unavailable" in report.warnings[0]
    for text in ["5 patrol missions", "41 frames", "blue Ford F150 truck entered 2 times", "23:58:00",
                 "5 alerts", "2 critical", "battery never fell below 88.0%"]:
        assert text in s, text


def test_summary_is_not_frame_concatenation(db, report):
    descriptions = [f["description"] for f in db.frames_between("00:00:00", "23:59:59", report.session_id)]
    assert not any(d in report.executive_summary for d in descriptions)
    assert len(report.executive_summary) < 900


def test_llm_summary_used_when_it_matches_facts(db):
    text = ("Across 5 missions the drone indexed 41 frames; the blue Ford F150 entered 2 times, and after a person "
            "loitered at the main gate a critical intrusion alert followed at 00:02:00.")
    r = SessionSummarizer(db, llm=FakeLLM(text)).build()
    assert r.summary_mode == "llm" and r.executive_summary == text and r.warnings == []


@pytest.mark.parametrize("bad", [
    "A burglary happened at 03:15.",                    # invented time
    "The drone indexed 412 frames and saw 17 trucks.",  # invented numbers
    "",                                                 # empty
])
def test_llm_summary_rejected_when_not_supported(db, bad):
    r = SessionSummarizer(db, llm=FakeLLM(bad)).build()
    assert r.summary_mode == "deterministic" and "rejected" in r.warnings[0]


def test_llm_failure_keeps_deterministic_summary(db):
    r = SessionSummarizer(db, llm=FakeLLM(LLMError("HTTP 500"))).build()
    assert r.summary_mode == "deterministic" and "HTTP 500" in r.warnings[0]


def test_needs_a_session(tmp_path):
    empty = Database(tmp_path / "e.db")
    empty.init_schema()
    with pytest.raises(ValueError):
        SessionSummarizer(empty, llm=LLMClient(api_key=""))


# --- Export and app -----------------------------------------------------------------------

def test_markdown_has_all_sections(report):
    md = to_markdown(report)
    for heading in ["Executive summary", "Significant events (chronological)", "Vehicles", "People",
                    "Locations", "Suspicious events", "Alerts", "Drone telemetry"]:
        assert f"## {heading}" in md
    assert "['" not in md  # no raw Python lists
