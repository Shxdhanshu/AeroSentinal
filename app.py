"""[9] AeroSentinel Streamlit dashboard: entry point, sidebar and navigation."""
from __future__ import annotations

import streamlit as st

import config
from dashboard import pages
from dashboard.ui import PAGES, apply_theme, bump_version, esc, get_db, llm_available, seed_samples
from modules.logger import get_logger

log = get_logger(__name__)


def load_sample() -> None:
    seed_samples(get_db())
    st.session_state.pending_session = "aerosentinel_day"
    bump_version()


def sidebar() -> None:
    db = get_db()
    with st.sidebar:
        st.markdown('<div class="as-muted" style="margin:-6px 0 12px 0">Agentic drone security analyst</div>',
                    unsafe_allow_html=True)
        sessions = [s["session_id"] for s in db.sessions()]  # samples are seeded by get_db() on a fresh database
        pending = st.session_state.pop("pending_session", None)
        if pending in sessions:  # set by a page (video analysis, frame injection) on the previous run
            st.session_state.session_id = pending
        if sessions:
            if st.session_state.get("session_id") not in sessions:
                st.session_state.session_id = "aerosentinel_day" if "aerosentinel_day" in sessions else sessions[-1]
            st.selectbox("Monitoring session", sessions, key="session_id")
        else:
            st.session_state.session_id = None
        label = "Reload sample data" if "aerosentinel_day" in sessions else "Load sample data"
        if st.button(label, width="stretch", type="secondary" if sessions else "primary"):
            with st.spinner("Processing the sample day and recorded video..."):
                load_sample()
            st.rerun()
        sid = st.session_state.get("session_id")
        if sid:
            pages.download_summary_button(db, sid)


def sidebar_footer() -> None:
    with st.sidebar:
        st.divider()
        llm = f"{config.LLM_PROVIDER} (on)" if llm_available() else "off: rule-based answers"
        sid = st.session_state.get("session_id")
        source = next((s["source"] for s in get_db().sessions() if s["session_id"] == sid), None)
        detection = {"simulated": "simulated (text frames)", "video": "YOLO on video frames"}.get(source, "-")
        st.markdown(f'<div class="as-muted">LLM: {esc(llm)}<br>Detection: {esc(detection)}<br>'
                    f'Index: SQLite</div>', unsafe_allow_html=True)


def main() -> None:
    st.set_page_config(page_title="AeroSentinel", page_icon="🛰️", layout="wide", initial_sidebar_state="expanded")
    apply_theme()
    st.logo(str(config.ROOT_DIR / "assets" / "logo.svg"), size="large")
    try:
        get_db()
    except Exception as exc:  # show the error instead of a blank page
        log.exception("Startup failed")
        st.error(f"Could not open the database: {exc}")
        return

    nav = {
        "overview": st.Page(pages.overview_page, title="Overview", icon="📊", default=True),
        "live": st.Page(pages.live_page, title="Live monitoring", icon="🎥", url_path="live"),
        "timeline": st.Page(pages.timeline_page, title="Event timeline", icon="🕒", url_path="timeline"),
        "alerts": st.Page(pages.alerts_page, title="Security alerts", icon="🚨", url_path="alerts"),
        "explorer": st.Page(pages.explorer_page, title="Frame explorer", icon="🔎", url_path="explorer"),
        "assistant": st.Page(pages.assistant_page, title="AI assistant", icon="💬", url_path="assistant"),
    }
    PAGES.update(nav)
    sidebar()
    page = st.navigation(list(nav.values()), position="sidebar")
    sidebar_footer()
    try:
        page.run()
    except Exception as exc:  # Streamlit's rerun/stop signals are BaseException, so they pass through
        log.exception("Page %s failed", page.title)
        st.error(f"This page hit an unexpected error ({exc.__class__.__name__}). The details are in the server log; "
                 "other pages still work. Reloading the sample day from the sidebar usually fixes data problems.")


if __name__ == "__main__":
    main()
