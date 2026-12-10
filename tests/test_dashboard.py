"""Dashboard: every page renders from real data, and buttons/filters/chat work."""
import pytest
from streamlit.testing.v1 import AppTest

import config
from modules.database import Database
from modules.pipeline import run_scenario

S = "aerosentinel_day"
TEMPLATE = """
import config
config.DB_PATH = {db!r}
config.LLM_API_KEY = ""
import streamlit as st
from dashboard.ui import apply_theme
apply_theme()
st.session_state.setdefault("session_id", {sid!r})
from dashboard import pages
pages.{page}()
"""


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "dash.db"
    with Database(path) as db:
        db.init_schema()
        run_scenario(config.SCENARIO_DIR / "aerosentinel_day.json", db)
    return str(path)


def page(db_path, name, sid=S):
    at = AppTest.from_string(TEMPLATE.format(db=db_path, sid=sid, page=name), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


def html(at) -> str:
    return " ".join(m.value for m in at.markdown)


# --- Overview -----------------------------------------------------------------------------

def test_overview_kpis_come_from_database(db_path):
    at = page(db_path, "overview_page")
    text = html(at)
    with Database(db_path) as db:
        c = db.counts(S)
        high = len(db.active_alerts(S, "HIGH"))
    for label, value in [("Frames processed", c["frames"]), ("Objects detected", c["detections"]),
                         ("Events", c["events"]), ("Alerts", c["alerts"]), ("High-priority active", high)]:
        assert f">{label}<" in text and f">{value}<" in text, label
    assert "5 patrol missions" in text  # executive summary


def test_overview_updates_after_acknowledging(db_path):
    with Database(db_path) as db:
        for a in db.active_alerts(S, "HIGH"):
            db.set_alert_status(S, a["alert_id"], "acknowledged")
    text = html(page(db_path, "overview_page"))
    assert ">High-priority active<" in text and ">0<" in text


def test_empty_state_without_session(tmp_path):
    empty = tmp_path / "empty.db"
    Database(empty).init_schema()
    at = AppTest.from_string(TEMPLATE.format(db=str(empty), sid=None, page="overview_page")
                             .replace('st.session_state.setdefault("session_id", None)',
                                      'st.session_state["session_id"] = None'), default_timeout=60).run()
    assert not at.exception and "Load sample data" in at.info[0].value


# --- Live monitoring ----------------------------------------------------------------------

def test_live_controls_step_and_reset(db_path):
    at = page(db_path, "live_page")
    assert at.slider(key="live_pos").value == 1
    next_btn = next(b for b in at.button if b.label == "Next ▶")
    next_btn.click().run()
    next(b for b in at.button if b.label == "Next ▶").click().run()
    assert at.session_state.live_pos == 3
    assert "Main gate closed" not in html(at) and "Parking area empty" in html(at)  # frame 3
    next(b for b in at.button if b.label == "⟲ Reset").click().run()
    assert at.session_state.live_pos == 1


def test_live_start_and_pause(db_path):
    at = page(db_path, "live_page")
    next(b for b in at.button if b.label == "▶ Start").click().run()
    assert at.session_state.live_playing is True
    assert "LIVE REPLAY" in html(at)
    next(b for b in at.button if b.label == "⏸ Pause").click().run()
    assert at.session_state.live_playing is False


def test_live_shows_frame_detections_and_alert(db_path):
    at = page(db_path, "live_page")
    at.session_state.live_pos = 30  # 23:58, loitering alert raised on this frame
    at.run()
    text = html(at)
    assert "pacing outside the main gate" in text and "Person loitering at main gate at night" in text
    assert any("person" in str(df.value) for df in at.dataframe)
    assert "Battery" in text and "Altitude" in text


# --- Timeline -----------------------------------------------------------------------------

def test_timeline_lists_all_events_and_filters(db_path):
    at = page(db_path, "timeline_page")
    table = at.dataframe[0].value
    assert len(table) == 25 and {"Start", "End", "Duration (s)", "Location", "Object"} <= set(table.columns)
    at.multiselect[2].select("loitering").run()  # activity filter
    table = at.dataframe[0].value
    assert len(table) == 1 and table.iloc[0]["Duration (s)"] == 360


def test_timeline_night_filter(db_path):
    at = page(db_path, "timeline_page")
    at.selectbox[0].select("night").run()
    assert set(at.dataframe[0].value["Day/night"]) == {"night"}


# --- Alerts -------------------------------------------------------------------------------

def test_alerts_page_shows_rule_engine_alerts(db_path):
    text = html(page(db_path, "alerts_page"))
    for words in ["Person loitering at main gate at night", "Recommended action", "restricted_zone_entry", "CRITICAL"]:
        assert words in text


def test_alerts_acknowledge_button_updates_database(db_path):
    at = page(db_path, "alerts_page")
    next(b for b in at.button if b.label == "Acknowledge").click().run()
    with Database(db_path) as db:
        assert sum(a["status"] == "acknowledged" for a in db.alerts(S)) == 1
    at.selectbox[0].select("Acknowledged").run()
    assert any(b.label == "Reopen" for b in at.button)


def test_alerts_severity_filter(db_path):
    at = page(db_path, "alerts_page")
    at.multiselect[0].set_value(["CRITICAL"]).run()
    assert "2 alerts" in " ".join(c.value for c in at.caption)


# --- Frame explorer -----------------------------------------------------------------------

def test_explorer_search_by_object_and_colour(db_path):
    at = page(db_path, "explorer_page")
    at.selectbox[0].select("truck").run()
    assert list(at.dataframe[0].value["Frame"]) == [6, 7, 11, 14, 16, 17, 25, 37, 38]
    at.selectbox[0].select("person").run()
    at.selectbox[1].select("black").run()
    assert len(at.dataframe[0].value) == 10


def test_explorer_time_range_across_midnight(db_path):
    at = page(db_path, "explorer_page")
    at.radio[0].set_value("Time range").run()
    at.text_input[0].set_value("23:58").run()
    at.text_input[1].set_value("00:02").run()
    assert list(at.dataframe[0].value["Frame"]) == [30, 31, 32, 33, 34]


def test_explorer_bad_time_shows_error(db_path):
    at = page(db_path, "explorer_page")
    at.radio[0].set_value("Time range").run()
    at.text_input[0].set_value("noon").run()
    assert at.error and "HH:MM" in at.error[0].value


def test_explorer_location_text_and_frame_id(db_path):
    at = page(db_path, "explorer_page")
    at.radio[0].set_value("Location").run()
    at.selectbox[0].select("restricted_zone").run()
    assert list(at.dataframe[0].value["Frame"]) == [4, 18, 19, 34, 35, 36, 39]
    at.radio[0].set_value("Text").run()
    at.text_input[0].set_value("fence").run()
    assert set(at.dataframe[0].value["Frame"]) == {4, 18, 34, 35}
    at.radio[0].set_value("Frame ID").run()
    at.number_input[0].set_value(30).run()
    assert "Frame 30" in " ".join(h.value for h in at.subheader)


# --- AI assistant -------------------------------------------------------------------------

def test_assistant_answers_with_evidence(db_path):
    at = page(db_path, "assistant_page")
    at.chat_input[0].set_value("How many times did the blue truck appear?").run()
    text = html(at)
    assert "entered 2x" in text and "08:03:00" in text
    assert any("evidence from: get_object_tracks" in c.value for c in at.caption)


def test_assistant_suggestion_button_and_clear(db_path):
    at = page(db_path, "assistant_page")
    next(b for b in at.button if b.label == "Show all high-priority alerts.").click().run()
    assert "#5 CRITICAL" in html(at)
    next(b for b in at.button if b.label == "Clear chat").click().run()
    assert at.session_state[f"chat::{S}"] == []


def test_assistant_session_summary_button(db_path):
    at = page(db_path, "assistant_page")
    next(b for b in at.button if b.label == "Session summary").click().run()
    assert "5 patrol missions" in html(at) and "Significant events" in html(at)


# --- Full app -----------------------------------------------------------------------------

def test_full_app_starts_with_navigation(db_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", db_path)
    at = AppTest.from_file(str(config.ROOT_DIR / "app.py"), default_timeout=60).run()
    assert not at.exception
    assert at.title[0].value == "Overview"
    assert at.selectbox(key="session_id").value == S
