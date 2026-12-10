"""Central settings for AeroSentinel. Values can be overridden with environment variables (.env)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

ROOT_DIR = Path(__file__).resolve().parent
DATA_DIR = ROOT_DIR / "data"
SCENARIO_DIR = DATA_DIR / "scenarios"
DB_PATH = Path(os.getenv("AEROSENTINEL_DB_PATH", ROOT_DIR / "database" / "aerosentinel.db"))
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# "simulated" = text frame descriptions, "yolo" = real video via OpenCV + YOLO
DETECTION_MODE = os.getenv("DETECTION_MODE", "simulated")
YOLO_MODEL = os.getenv("YOLO_MODEL", str(ROOT_DIR / "models" / "yolov8n.pt"))  # auto-downloads on first use
YOLO_CONF_THRESHOLD = float(os.getenv("YOLO_CONF_THRESHOLD", "0.35"))
# COCO classes that matter for property security; everything else YOLO finds is ignored
YOLO_CLASSES: list[str] = ["person", "bicycle", "car", "motorcycle", "bus", "truck", "dog", "cat", "backpack"]

# Video frame extraction: keep one frame every N seconds of video
FRAME_SAMPLE_EVERY_S = float(os.getenv("FRAME_SAMPLE_EVERY_S", "1.0"))
VIDEO_MAX_FRAMES = int(os.getenv("VIDEO_MAX_FRAMES", "300"))
VIDEO_START_TIME = os.getenv("VIDEO_START_TIME", "12:00:00")  # clock time of the first frame (sets day/night rules)
VIDEO_ZONE = os.getenv("VIDEO_ZONE", "main_gate")  # zone a fixed-view video is watching
IOU_TRACK_THRESHOLD = 0.3  # video mode: same label + box overlap >= this between frames = same object
VIDEO_FRAMES_DIR = DATA_DIR / "video_frames"
DETECTIONS_DIR = DATA_DIR / "detections"

# LLM (provider-agnostic; see modules/llm_client.py)
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini")  # gemini | groq | openai
LLM_MODEL = os.getenv("LLM_MODEL", "")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "")  # optional: any OpenAI-compatible endpoint
LLM_TIMEOUT_S = float(os.getenv("LLM_TIMEOUT_S", "30"))
AGENT_MAX_TOOL_ROUNDS = 5
AGENT_HISTORY_TURNS = 6  # past question/answer pairs kept for follow-up questions
AGENT_MAX_ITEMS = 40  # cap list sizes sent to the LLM
ASSISTANT_MAX_PER_MINUTE = int(os.getenv("ASSISTANT_MAX_PER_MINUTE", "8"))  # per browser session, protects the API key on a public deploy

# Property zones the drone patrols: name -> (metres north, metres east) of the dock/main gate
ZONE_OFFSETS_M: dict[str, tuple[float, float]] = {
    "main_gate": (0.0, 0.0),
    "garage": (40.0, -30.0),
    "parking": (-50.0, 20.0),
    "restricted_zone": (60.0, 70.0),
}
ZONES: list[str] = list(ZONE_OFFSETS_M)
RESTRICTED_ZONES: list[str] = ["restricted_zone"]

# Telemetry simulation defaults (all overridable via TelemetryConfig)
SIM_BASE_LAT = 22.2530  # property origin (main gate)
SIM_BASE_LON = 84.9010
SIM_START_TIME = "23:55:00"
SIM_INTERVAL_S = 20
SIM_NUM_RECORDS = 32
SIM_CRUISE_ALT_M = 45.0
SIM_ALT_JITTER_M = 3.0
SIM_POS_JITTER_M = 2.0
SIM_BATTERY_START = 100.0
SIM_BATTERY_DRAIN_PER_MIN = 0.8
SIM_FRAMES_PER_ZONE = 4  # how many frames the drone watches a zone before moving on
SIM_RECHARGE_GAP_S = 600  # a gap longer than this = drone docked and recharged (new mission)
SIM_SEED = 42

# Alert rule thresholds
NIGHT_START_HOUR = 22
NIGHT_END_HOUR = 5
LOITER_MIN_FRAMES = 3
LOITER_MIN_DURATION_S = 180  # a person staying 3+ minutes in one zone = loitering
EVENT_MAX_GAP_S = 120  # an object unseen this long is considered gone (event closed)
EVENT_ABSENT_FRAMES = 2  # consecutive in-view frames without the object before its event closes (detector dropouts)
ALERT_REPEAT_WINDOW_S = 600  # same alert for the same object/place within this window = duplicate (unless it escalates)
STATIONARY_MAX_SHIFT = 0.05  # video mode: box centre moving < 5% of frame diagonal = stationary
REPEAT_VEHICLE_MIN_ENTRIES = 2  # same vehicle entering this many separate times in a session
LOW_BATTERY_PCT = 20.0
SAFE_ALTITUDE_RANGE_M: tuple[float, float] = (20.0, 120.0)
WORK_HOURS: tuple[int, int] = (7, 19)  # 07:00-18:59 counts as working hours

# Alert rules. Every threshold and severity lives here; the engine has no hidden numbers.
# Severity levels: LOW, MEDIUM, HIGH, CRITICAL.
ALERT_RULES: dict[str, dict] = {
    "night_gate_loitering": {
        "enabled": True,
        "zones": ["main_gate"],
        "labels": ["person"],
        "min_duration_s": LOITER_MIN_DURATION_S,
        "min_frames": LOITER_MIN_FRAMES,
        "severity": "HIGH",
    },
    "restricted_zone_entry": {
        "enabled": True,
        "zones": RESTRICTED_ZONES,
        "labels": ["person", "car", "truck", "van", "bus", "motorcycle", "bicycle"],
        "work_hours": WORK_HOURS,
        "severity_work_hours": "LOW",  # e.g. maintenance staff in daylight: logged, not escalated
        "severity_after_hours": "HIGH",
        "severity_after_prior_alert": "CRITICAL",  # same track already raised a loitering alert
    },
    "repeated_vehicle": {
        "enabled": True,
        "min_entries": REPEAT_VEHICLE_MIN_ENTRIES,
        "severity": "MEDIUM",  # identity backed by stated make/model or tracker id
        "severity_appearance_only": "LOW",  # only colour matches: could be a different vehicle
    },
    "unsafe_altitude": {
        "enabled": True,
        "min_m": SAFE_ALTITUDE_RANGE_M[0],
        "max_m": SAFE_ALTITUDE_RANGE_M[1],
        "critical_below_m": 10.0,
        "severity": "HIGH",
    },
    "low_battery": {
        "enabled": True,
        "warn_pct": LOW_BATTERY_PCT,
        "critical_pct": 10.0,
    },
    "night_vehicle_movement": {
        "enabled": True,
        "labels": ["car", "truck", "van", "bus", "motorcycle"],
        "actions": ["moving", "entering", "leaving"],
        "correlation_window_s": 600,  # escalate if a HIGH/CRITICAL person alert happened this recently
        "severity": "HIGH",
        "severity_correlated": "CRITICAL",
    },
}
