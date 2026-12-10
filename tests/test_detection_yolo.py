"""Video mode, part 2: YOLO detector.

Unit tests use a fake model (fast, no weights needed). The integration test runs the real
YOLO model and is skipped when ultralytics or the weights are not available.
"""
import importlib.util
from pathlib import Path

import cv2
import numpy as np
import pytest

import config
from modules.detection import YoloDetector, estimate_color, run_detection
from modules.models import Frame
from modules.video_processor import OpenCVVideoSource


class FakeBox:
    def __init__(self, cls, conf, xyxy):
        self.cls, self.conf, self.xyxy = np.array([cls]), np.array([conf]), np.array([xyxy], float)


class FakeResult:
    names = {0: "person", 2: "car", 7: "truck", 56: "chair"}

    def __init__(self, boxes):
        self.boxes = boxes


class FakeModel:
    def __init__(self, boxes=None, fail=False):
        self.boxes, self.fail, self.calls = boxes or [], fail, []

    def predict(self, image, conf, verbose):
        self.calls.append(conf)
        if self.fail:
            raise RuntimeError("GPU on fire")
        return [FakeResult(self.boxes)]


def image_with_blue_box():
    img = np.full((200, 200, 3), 128, np.uint8)
    img[50:150, 50:150] = (200, 60, 20)  # BGR blue
    return img


def frame(img=None):
    return Frame(frame_id=3, ts="00:00:03", source="video", frame_number=30, video_time_s=3.0,
                 image=image_with_blue_box() if img is None else img)


def test_labels_confidence_and_bbox_extracted():
    model = FakeModel([FakeBox(7, 0.9123, [50.4, 50, 149.6, 150])])
    det = YoloDetector(model=model, conf_threshold=0.4).detect(frame())[0]
    assert det.label == "truck" and det.confidence == 0.912
    assert det.bbox == (50, 50, 150, 150)
    assert det.attributes == {"color": "blue", "color_method": "hsv_estimate"}
    assert model.calls == [0.4]


def test_no_make_model_or_identity_in_yolo_output():
    dets = YoloDetector(model=FakeModel([FakeBox(7, 0.9, [50, 50, 150, 150]),
                                         FakeBox(0, 0.8, [0, 0, 40, 90])])).detect(frame())
    for d in dets:
        assert not {"make", "model", "identity", "name"} & d.attributes.keys()


def test_irrelevant_classes_filtered():
    dets = YoloDetector(model=FakeModel([FakeBox(56, 0.9, [0, 0, 10, 10])])).detect(frame())
    assert dets == []


def test_frame_with_no_objects():
    assert YoloDetector(model=FakeModel([])).detect(frame()) == []


def test_model_error_is_contained():
    assert YoloDetector(model=FakeModel(fail=True)).detect(frame()) == []


def test_frame_without_image_rejected():
    with pytest.raises(ValueError):
        YoloDetector(model=FakeModel()).detect(Frame(frame_id=1, ts="00:00:00", description="text only"))


@pytest.mark.parametrize("bgr, name", [((200, 60, 20), "blue"), ((20, 20, 220), "red"),
                                       ((10, 10, 10), "black"), ((245, 245, 245), "white"),
                                       ((40, 200, 40), "green")])
def test_colour_estimate(bgr, name):
    img = np.zeros((100, 100, 3), np.uint8)
    img[:] = bgr
    assert estimate_color(img, (0, 0, 100, 100)) == name


def test_colour_estimate_empty_box():
    assert estimate_color(np.zeros((10, 10, 3), np.uint8), (5, 5, 5, 5)) is None


# --- Integration: real YOLO on a real video -----------------------------------------------

needs_yolo = pytest.mark.skipif(importlib.util.find_spec("ultralytics") is None,
                                reason="ultralytics not installed")


@pytest.fixture(scope="module")
def sample_video(tmp_path_factory) -> Path:
    """2 s empty scene + 2 s street scene with people and a bus (ultralytics sample image)."""
    from ultralytics.utils import ASSETS

    img = cv2.resize(cv2.imread(str(ASSETS / "bus.jpg")), (480, 640))
    path = tmp_path_factory.mktemp("vid") / "street.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 5, (480, 640))
    for _ in range(10):
        writer.write(np.full((640, 480, 3), 90, np.uint8))
    for _ in range(10):
        writer.write(img)
    writer.release()
    return path


@needs_yolo
def test_real_yolo_on_video(sample_video):
    try:
        detector = YoloDetector(config.YOLO_MODEL)
    except RuntimeError as exc:  # weights could not be downloaded
        pytest.skip(str(exc))
    records = run_detection(OpenCVVideoSource(sample_video, sample_every_s=1.0).frames(), detector)

    assert [r["frame_number"] for r in records] == [0, 5, 10, 15]
    assert records[0]["no_objects"] and records[1]["no_objects"]  # empty scene
    street = records[2]["detections"]
    labels = [d["label"] for d in street]
    assert labels.count("person") >= 2 and "bus" in labels
    for d in street:
        assert 0 < d["confidence"] <= 1
        x1, y1, x2, y2 = d["bbox"]
        assert 0 <= x1 < x2 <= 480 and 0 <= y1 < y2 <= 640
