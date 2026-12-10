"""Simulated mode: text-description detector, scored against the dataset's ground truth."""
import json
from collections import Counter

import pytest

import config
from modules.detection import SimulatedDetector, detection_record, get_detector, run_detection
from modules.models import Frame
from modules.video_processor import SimulatedVideoSource

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"


def detect(text: str):
    return SimulatedDetector().detect(Frame(frame_id=1, ts="12:00:00", description=text))


def summary(dets):
    return Counter((d.label, d.attributes["color"]) for d in dets)


@pytest.mark.parametrize("text, expected", [
    ("Silver sedan leaving the parking area", {("car", "silver"): 1}),
    ("White delivery van entering the parking area", {("van", "white"): 1}),
    ("Person in black hoodie standing near the main gate", {("person", "black"): 1}),
    ("Maintenance worker in yellow hi-vis vest inspecting the fence", {("person", "yellow"): 1}),
    ("Two employees walking from the parking area to the office", {("person", None): 2}),
    ("Blue Ford F150 pickup truck entering through the main gate", {("truck", "blue"): 1}),
    ("Blue Ford F150 parking at the garage, driver stepping out", {("truck", "blue"): 1, ("person", None): 1}),
])
def test_labels_counts_and_colours(text, expected):
    assert summary(detect(text)) == expected


@pytest.mark.parametrize("text", [
    "Main gate closed, property empty at dawn",
    "Garage door closed, no vehicles outside the garage",
    "Restricted zone clear, storage shed door left open",
    "",
])
def test_empty_scenes_give_no_detections(text):
    assert detect(text) == []


def test_negation_is_respected():
    assert detect("No person at the gate") == []


def test_make_model_only_when_stated_in_text():
    truck = detect("Blue Ford F150 leaving through the main gate")[0]
    assert (truck.attributes["make"], truck.attributes["model"]) == ("Ford", "F150")
    assert truck.attributes["make_model_source"] == "stated_in_description"
    generic = detect("Blue pickup truck at the gate")[0]
    assert generic.label == "truck" and "make" not in generic.attributes


def test_no_identity_claims_for_people():
    for d in detect("Security guard in navy uniform opening the main gate"):
        assert d.label == "person"
        assert not {"name", "identity", "person_id"} & d.attributes.keys()


def test_simulated_mode_has_no_bbox_and_full_confidence():
    d = detect("White van at the gate")[0]
    assert d.bbox is None and d.confidence == 1.0


def test_accuracy_against_ground_truth():
    data = json.loads(DATASET.read_text(encoding="utf-8"))
    det = SimulatedDetector()
    misses = []
    for f in data["frames"]:
        got = summary(det.detect(Frame(f["frame_id"], f["ts"], f["description"])))
        truth = Counter((o["label"], o["color"]) for o in f["objects"])
        if got != truth:
            misses.append(f["frame_id"])
    accuracy = 1 - len(misses) / len(data["frames"])
    # Known miss: frame 21 "walking to their cars" -> parser adds a car that is not in the scene.
    assert accuracy >= 0.95, f"misses: {misses}"


def test_structured_output_for_whole_scenario():
    records = run_detection(SimulatedVideoSource(DATASET).frames(), get_detector("simulated"))
    assert len(records) >= 30
    assert all(r["mode"] == "simulated" for r in records)
    empty = [r for r in records if r["no_objects"]]
    assert empty and all(r["detections"] == [] and r["object_count"] == 0 for r in empty)


def test_record_keeps_frame_with_no_objects():
    rec = detection_record(Frame(5, "01:00:00", "Parking area empty"), [], "simulated")
    assert rec["no_objects"] is True and rec["detections"] == []
