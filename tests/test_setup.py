"""Smoke tests: every module imports, DB schema builds, scenario loads."""
import importlib

import pytest

import config

MODULES = [
    "modules.models", "modules.logger", "modules.video_processor", "modules.telemetry",
    "modules.detection", "modules.events", "modules.context", "modules.alerts",
    "modules.database", "modules.llm_client", "modules.agent", "modules.pipeline",
]


@pytest.mark.parametrize("name", MODULES)
def test_module_imports(name):
    importlib.import_module(name)


def test_database_schema_created():
    from modules.database import Database

    db = Database(":memory:")
    db.init_schema()
    assert {"frames", "detections", "events", "tracks", "alerts", "frames_fts"} <= set(db.table_names())


def test_sample_scenario_loads():
    from modules.video_processor import SimulatedVideoSource

    frames = list(SimulatedVideoSource(config.SCENARIO_DIR / "sample_day.json").frames())
    assert len(frames) >= 30 and frames[0].frame_id == 1


def test_missing_scenario_raises():
    from modules.video_processor import SimulatedVideoSource

    with pytest.raises(FileNotFoundError):
        list(SimulatedVideoSource(config.SCENARIO_DIR / "nope.json").frames())


def test_unknown_detection_mode_raises():
    from modules.detection import get_detector

    with pytest.raises(ValueError):
        get_detector("bad-mode")
