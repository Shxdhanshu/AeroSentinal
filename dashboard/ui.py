"""Shared dashboard helpers: theme CSS, cards, badges, database/session access, cached report."""
from __future__ import annotations

import html
from pathlib import Path
from typing import Any

import streamlit as st

import config
from modules.database import Database
from modules.llm_client import LLMClient
from modules.logger import get_logger
from modules.summary import SessionReport, SessionSummarizer

SEV_COLOR = {"CRITICAL": "#EF4444", "HIGH": "#F97316", "MEDIUM": "#EAB308", "LOW": "#3B82F6"}
SEVERITIES = ["CRITICAL", "HIGH", "MEDIUM", "LOW"]
ACTIVITY_COLOR = {"entering": "#22C55E", "leaving": "#A855F7", "passing_through": "#14B8A6", "loitering": "#EF4444",
                  "parked": "#64748B", "stationary": "#94A3B8", "moving": "#3B82F6", "present": "#475569"}
PAGES: dict[str, Any] = {}  # filled by app.py so pages can link to each other
log = get_logger(__name__)

CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap');
html, body, [data-testid="stAppViewContainer"], .stMarkdown, button, input, textarea, select {
  font-family: 'Inter', 'Segoe UI', system-ui, -apple-system, sans-serif;
}
[data-testid="stAppViewContainer"] { background: radial-gradient(1200px 600px at 10% -10%, #13203B 0%, #0B1220 55%); }
[data-testid="stSidebar"] { background: #0A1020; border-right: 1px solid #1B2540; }
.block-container { padding-top: 1.4rem; padding-bottom: 3rem; max-width: 1440px; }
h1, h2, h3 { font-weight: 650; letter-spacing: -0.015em; color: #F1F5F9; }
h1 { font-size: 1.75rem !important; margin-bottom: 0.1rem !important; }
h3 { font-size: 1.1rem !important; margin-top: 0.6rem !important; }
.as-sub { color: #8B9BB4; margin: 0 0 1.1rem 0; font-size: 0.95rem; }
.as-card { background: #111A2E; border: 1px solid #1F2A44; border-radius: 12px; padding: 16px 18px; height: 100%; }
.as-card + .as-card { margin-top: 12px; }
.as-kpi { background: #111A2E; border: 1px solid #1F2A44; border-radius: 12px; padding: 14px 16px;
          border-top: 3px solid var(--accent, #3B82F6); }
.as-kpi-label { color: #8B9BB4; font-size: 0.82rem; font-weight: 500; }
.as-kpi-value { color: #F8FAFC; font-size: 1.85rem; font-weight: 700; line-height: 1.15; margin-top: 4px;
                font-variant-numeric: tabular-nums; }
.as-kpi-sub { color: #64748B; font-size: 0.78rem; margin-top: 2px; }
.as-stat { background: #0F182B; border: 1px solid #1F2A44; border-radius: 10px; padding: 10px 12px; }
.as-stat-label { color: #8B9BB4; font-size: 0.76rem; }
.as-stat-value { color: #F1F5F9; font-size: 1.15rem; font-weight: 650; margin-top: 2px; white-space: nowrap;
                 font-variant-numeric: tabular-nums; }
.as-badge { display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 0.74rem; font-weight: 600;
            border: 1px solid currentColor; }
.as-chip { display: inline-block; padding: 2px 9px; margin: 2px 4px 2px 0; border-radius: 6px; font-size: 0.78rem;
           background: #18233D; color: #CBD5E1; border: 1px solid #243152; }
.as-mono { font-family: 'JetBrains Mono', ui-monospace, monospace; font-size: 0.84rem; color: #94A3B8; }
.as-alert { background: #111A2E; border: 1px solid #1F2A44; border-left: 4px solid var(--sev, #3B82F6);
            border-radius: 10px; padding: 14px 16px; margin-bottom: 8px; }
.as-alert-title { font-weight: 600; font-size: 1.0rem; color: #F1F5F9; margin: 6px 0 4px 0; }
.as-alert p { margin: 4px 0; color: #CBD5E1; font-size: 0.92rem; }
.as-label { color: #8B9BB4; font-size: 0.8rem; font-weight: 600; }
.as-frame { background: linear-gradient(180deg, #0F1A30 0%, #0B1424 100%); border: 1px solid #22305A;
            border-radius: 14px; padding: 22px; min-height: 190px; position: relative; }
.as-frame-desc { font-size: 1.2rem; color: #E2E8F0; line-height: 1.45; margin-top: 10px; }
.as-rec { color: #F87171; font-weight: 600; font-size: 0.8rem; }
.as-muted { color: #64748B; font-size: 0.85rem; }
div[data-testid="stChatMessage"] { background: #0F182B; border: 1px solid #1B2540; border-radius: 12px; }
</style>
"""


def apply_theme() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def esc(value: Any) -> str:
    return html.escape("" if value is None else str(value))


def page_header(title: str, subtitle: str) -> None:
    st.title(title)
    st.markdown(f'<p class="as-sub">{esc(subtitle)}</p>', unsafe_allow_html=True)


def kpi(col, label: str, value: Any, sub: str = "", accent: str = "#3B82F6") -> None:
    col.markdown(
        f'<div class="as-kpi" style="--accent:{accent}"><div class="as-kpi-label">{esc(label)}</div>'
        f'<div class="as-kpi-value">{esc(value)}</div><div class="as-kpi-sub">{esc(sub)}</div></div>',
        unsafe_allow_html=True)


def stat_grid(items: list[tuple[str, Any]], columns: int = 3) -> None:
    """Small labelled values in a grid (used for telemetry), sized so values never truncate."""
    cells = "".join(f'<div class="as-stat"><div class="as-stat-label">{esc(k)}</div>'
                    f'<div class="as-stat-value">{esc(v)}</div></div>' for k, v in items)
    st.markdown(f'<div style="display:grid;grid-template-columns:repeat({columns},minmax(0,1fr));gap:8px">{cells}</div>',
                unsafe_allow_html=True)


def badge(text: str, color: str) -> str:
    return f'<span class="as-badge" style="color:{color}">{esc(text)}</span>'


def sev_badge(severity: str) -> str:
    return badge(severity, SEV_COLOR.get(severity, "#94A3B8"))


def chips(items: list[str]) -> str:
    return "".join(f'<span class="as-chip">{esc(i)}</span>' for i in items)


def card(body_html: str) -> None:
    st.markdown(f'<div class="as-card">{body_html}</div>', unsafe_allow_html=True)


def pretty_zone(zone: str | None) -> str:
    return (zone or "-").replace("_", " ")


def show_image(path: str | None, caption: str | None = None) -> bool:
    if not path:
        return False
    p = Path(path)
    p = p if p.is_absolute() else config.ROOT_DIR / p  # stored relative to the project root
    try:
        p.resolve().relative_to(config.ROOT_DIR.resolve())  # only serve files from inside the project
    except ValueError:
        return False
    if p.exists():
        st.image(str(p), caption=caption, width="stretch")
        return True
    return False


# --- data access ------------------------------------------------------------------------

@st.cache_resource
def _ensure_schema(path: str) -> bool:
    """Create/upgrade the schema once per process, and load the bundled samples into an empty database
    (a fresh cloud deploy starts with no data). cache_resource runs this once even if visitors arrive together."""
    with Database(path) as db:
        db.init_schema()
        if not db.sessions():
            try:
                seed_samples(db)
            except Exception:  # the app still opens; the sidebar button can retry
                log.exception("Loading the bundled samples failed")
    return True


def seed_samples(db: Database) -> None:
    """Store the simulated day and the recorded real-video (YOLO) sample. Day is saved last so it is the default."""
    from modules.pipeline import replay_video_sample, run_scenario, save_analysis

    video = config.DATA_DIR / "samples" / "video_sample.json"
    if video.exists():
        save_analysis(db, replay_video_sample(video))
    run_scenario(config.SCENARIO_DIR / "aerosentinel_day.json", db)


def get_db() -> Database:
    """One SQLite connection per browser session (a single shared connection is not safe across
    Streamlit's threads when several reviewers use the app at once; WAL mode allows parallel readers)."""
    path = str(config.DB_PATH)
    _ensure_schema(path)
    key = f"_db::{path}"
    if key not in st.session_state:
        st.session_state[key] = Database(path)
    return st.session_state[key]


def current_session() -> str | None:
    return st.session_state.get("session_id")


def data_version() -> int:
    return st.session_state.setdefault("data_version", 0)


def bump_version() -> None:
    st.session_state["data_version"] = data_version() + 1


def llm_available() -> bool:
    return LLMClient().available


def get_report(db: Database, session_id: str, use_llm: bool | None = None, force: bool = False) -> SessionReport:
    """Session summary, cached per session/data version so the LLM is not called on every rerun."""
    use_llm = llm_available() if use_llm is None else use_llm
    key = f"report::{session_id}::{use_llm}::{data_version()}"
    if force or key not in st.session_state:
        st.session_state[key] = SessionSummarizer(db, session_id).build(use_llm=use_llm)
    return st.session_state[key]


def require_session() -> tuple[Database, str] | None:
    """Every page calls this first; shows an empty state when no data is loaded."""
    db = get_db()
    sid = current_session()
    if not sid:
        st.info("No monitoring session loaded yet. Use **Load sample data** in the sidebar to process the "
                "simulated property scenario.")
        return None
    return db, sid
