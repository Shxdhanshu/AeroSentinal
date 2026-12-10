# AeroSentinel – Agentic Drone Security Analyst

[![Open in Streamlit](https://static.streamlit.io/badges/streamlit_badge_black_white.svg)](https://aerosentinal-g9qrlhpncquclvhzbuznhi.streamlit.app/)

**Live App:** https://aerosentinal-g9qrlhpncquclvhzbuznhi.streamlit.app/

Processes drone video frames and telemetry, detects objects and events, keeps context across
frames, raises security/safety alerts, indexes every frame in SQLite, and answers questions
about surveillance history.

## Setup

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements-dev.txt   # app + pytest (requirements.txt alone = what the cloud installs)
cp .env.example .env                 # then add your LLM_API_KEY
```

Public deployment (Streamlit Community Cloud): see [DEPLOYMENT.md](DEPLOYMENT.md).

Video analysis treats a clip as a fixed view of one zone (`VIDEO_ZONE`) starting at `VIDEO_START_TIME`
(both also settable in the dashboard); YOLO boxes are linked across frames with a small IoU tracker.

Real video mode (local only, heavy): `pip install ultralytics==8.4.231`. Weights (`models/yolov8n.pt`) download on first use.
Without it (e.g. on the cloud) the app replays a recorded YOLO run of `sample_property.mp4` from `data/samples/`
(rebuild with `python -m data.build_video_sample`); detections are the saved YOLO output, context and alerts run live.

## Detection modes

```bash
# Simulated: text frame descriptions -> data/detections/aerosentinel_day_simulated.json
python -m modules.detection --mode simulated

# Video: OpenCV frame extraction + YOLO -> data/detections/<video>_yolo.json
python -m modules.detection --mode yolo --video data/videos/sample_property.mp4 --every 1.0
```

Events, tracks and alerts for the sample day: `python -m modules.pipeline` -> `data/events/`

Frame index (SQLite, `database/aerosentinel.db`): `python -m modules.pipeline` also stores the day.
Search with `modules.database.Database`: `get_frame`, `frames_by_object`, `frames_between`
(clock times wrap past midnight; ISO datetimes are exact), `frames_by_location`, `frames_for_event`,
`search_text`, `event_history`, `active_alerts`.

AI agent: `python -m modules.agent "What happened near the main gate?"` (no question = chat loop).
Set `LLM_PROVIDER` (gemini | groq | openai) and `LLM_API_KEY` in `.env`; without a key the agent
answers with a rule-based fallback from the same database tools.

Session summary: the dashboard's **Summary** tab (or `modules.summary.SessionSummarizer`) builds a report
from stored events, tracks, alerts and telemetry, plus an executive summary (LLM-written when a key is set,
checked against the facts; rule-based otherwise). Downloadable as Markdown/JSON.

Alert rules and thresholds: `ALERT_RULES` in `config.py` (deterministic, no LLM). The same alert for the same
object (or, without identity evidence, the same object type at the same place) within `ALERT_REPEAT_WINDOW_S` is
suppressed unless it escalates. Events tolerate `EVENT_ABSENT_FRAMES` missed detections before closing.
The AI assistant is limited to `ASSISTANT_MAX_PER_MINUTE` LLM questions per browser session.

YOLO reports generic classes only (person, car, truck...). Colour in video mode is an HSV estimate.
Vehicle make/model appears only when a text description states it; no mode identifies individuals.

## Dashboard

`streamlit run app.py`. On a fresh database two sessions load automatically: the simulated day (`aerosentinel_day`,
shown first) and the recorded real-video run (`video_sample_property`).

| Page | What it shows (all from SQLite) |
|---|---|
| Overview | KPIs, one-sentence session summary, executive summary, alert/event/detection charts, drone battery and altitude |
| Live monitoring | Frame-by-frame replay (start, pause, reset, step, speed), detections, telemetry, drone position map; **Inject a frame** (type a new observation, location, time, altitude, battery and watch it go through detection, context and alerts); video playback and YOLO video analysis |
| Event timeline | Filterable Gantt chart and table of events with start, end, duration; per-event frames and object history; activity log in the assignment's format (`Blue Ford F150 truck parked at garage, 08:04.`) with .txt download |
| Security alerts | Severity/category/status filters, explanations, recommended actions, evidence, acknowledge/resolve |
| Frame explorer | Search by object (+colour), time range (midnight-safe), location, text or frame id; frame detail |
| AI assistant | Chat with evidence-backed answers, suggested questions, session summary |

## Run

```bash
streamlit run app.py
pytest -q                          # all tests
pytest tests/test_detection_simulated.py   # simulated mode only
pytest tests/test_video_processing.py tests/test_detection_yolo.py   # video mode only
```

## Testing

```bash
pytest -q                       # 380 tests (1 skips without ultralytics)
python tests/audit_report.py    # runs the suite and writes reports/TEST_REPORT.md from the JUnit results
```

`tests/test_audit.py` covers the 15 audited areas plus an end-to-end session; each test records its
expected and actual result. The report reads statuses only from pytest's JUnit XML, so a test that did
not run cannot be shown as passed. Tests never call a real LLM (a fixture blanks the API key).

## Layout

| Path | Purpose |
|---|---|
| `app.py` | Streamlit dashboard |
| `config.py` | Settings, zones, alert thresholds |
| `modules/` | Pipeline modules (video, telemetry, detection, events, context, alerts, database, agent) |
| `data/build_dataset.py` | Rebuilds the frame dataset: `python data/build_dataset.py` |
| `data/scenarios/` | Simulated days (text frames + telemetry) |
| `data/samples/` | Recorded YOLO run (detections + 8 frame images) replayed on the cloud |
| `database/` | SQLite file (created at runtime) |
| `tests/` | Pytest suite |
| `reports/` | Report assets and PDF |
