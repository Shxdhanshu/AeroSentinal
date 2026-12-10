"""[3] Object detection: turns a Frame into a list of Detections.

Two separate modes:
  * simulated - reads the frame's text description (keyword parser; LLM parser comes later).
  * yolo      - runs YOLO on real video frames; colour is an OpenCV estimate from pixels.

Honesty rules: YOLO only gives a generic class ("truck", "person"). Make/model is reported only
when the text description states it (simulated mode), and is tagged with where it came from.
No mode identifies individual people.
"""
from __future__ import annotations

import argparse
import json
import re
from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import config
from modules.logger import get_logger
from modules.models import Detection, Frame

log = get_logger(__name__)


class Detector(ABC):
    mode: str = ""

    @abstractmethod
    def detect(self, frame: Frame) -> list[Detection]:
        """Return detections for one frame (empty list when nothing is found)."""


# --- Simulated mode ------------------------------------------------------------------------

NOUN_TO_LABEL: dict[str, str] = {
    **dict.fromkeys(["person", "people", "man", "woman", "guard", "employee", "employees", "courier",
                     "worker", "workers", "driver", "intruder", "visitor"], "person"),
    **dict.fromkeys(["truck", "trucks", "pickup"], "truck"),
    **dict.fromkeys(["van", "vans"], "van"),
    **dict.fromkeys(["car", "cars", "sedan", "suv"], "car"),
    **dict.fromkeys(["motorcycle", "motorbike", "scooter"], "motorcycle"),
    **dict.fromkeys(["bicycle", "bike"], "bicycle"),
    "cat": "cat", "dog": "dog",
}
# Make/model only when the description names it: (tokens) -> (label, make, model)
KNOWN_MODELS: dict[tuple[str, str], tuple[str, str, str]] = {("ford", "f150"): ("truck", "Ford", "F150")}
COLORS = {"black", "white", "gray", "grey", "silver", "red", "blue", "green", "yellow", "navy",
          "orange", "brown", "purple"}
NUMBERS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5}
NEGATIONS = {"no", "without"}
# Verb -> action. Only words that actually say what the object is doing.
ACTION_WORDS: dict[str, str] = {
    **dict.fromkeys(["entering", "enters", "entered", "arriving", "arrives"], "entering"),
    **dict.fromkeys(["leaving", "leaves", "exiting", "exits", "departing"], "leaving"),
    **dict.fromkeys(["approaching", "approaches"], "approaching"),
    **dict.fromkeys(["parked", "parking", "standing", "loitering", "waiting", "still", "unloading",
                     "inspecting", "using", "opening", "closing", "sitting"], "stationary"),
    **dict.fromkeys(["walking", "moving", "pacing", "climbing", "crossing", "running", "stepping",
                     "intruding", "driving"], "moving"),
}
DESTINATION_WORDS = {"to", "toward", "towards"}  # "walking to their cars": a destination, not seen in frame
POSSESSIVES = {"their", "his", "her"}
OUT_VERBS = {"walking", "walks", "driving", "drives", "going", "heading", "running"}  # "walking out" = leaving


class SimulatedDetector(Detector):
    """Keyword parser over text descriptions. Deterministic and offline."""

    mode = "simulated"

    def detect(self, frame: Frame) -> list[Detection]:
        if not frame.description:
            log.debug("Frame %s has no description", frame.frame_id)
            return []
        tokens = re.findall(r"[a-z0-9]+", frame.description.lower())
        used: set[int] = set()
        # (index of the noun, last index of the noun phrase, kwargs for _make, count)
        mentions: list[tuple[int, int, dict, int]] = []

        for i, tok in enumerate(tokens):
            if i in used:
                continue
            nxt = tokens[i + 1] if i + 1 < len(tokens) else ""
            if (tok, nxt) in KNOWN_MODELS:
                label, make, model = KNOWN_MODELS[(tok, nxt)]
                used.update({i, i + 1})
                # "Ford F150 pickup truck" is one truck, not three
                used.update(j for j in range(i + 2, min(i + 4, len(tokens))) if NOUN_TO_LABEL.get(tokens[j]) == label)
                end = max(j for j in used if j >= i and j < i + 4)
                mentions.append((i, end, dict(label=label, color=self._color(tokens, i), make=make, model=model), 1))
            elif tok in NOUN_TO_LABEL:
                if NEGATIONS & set(tokens[max(0, i - 3):i]):
                    continue  # "no vehicles", "without a car"
                if i >= 2 and tokens[i - 1] in POSSESSIVES and tokens[i - 2] in DESTINATION_WORDS:
                    continue  # "walking to their cars": where they are going, not an object in view
                used.add(i)
                end = i
                if tok == "pickup" and nxt in ("truck", "trucks"):
                    used.add(i + 1)
                    end = i + 1
                count = next((NUMBERS[t] for t in reversed(tokens[max(0, i - 2):i]) if t in NUMBERS), 1)
                mentions.append((i, end, dict(label=NOUN_TO_LABEL[tok], color=self._color(tokens, i)), count))

        found: list[Detection] = []
        for k, (_, end, kwargs, count) in enumerate(mentions):
            span_end = mentions[k + 1][0] if k + 1 < len(mentions) else len(tokens)
            action = self._action(tokens[end + 1:span_end])
            found.extend(self._make(frame, action=action, **kwargs) for _ in range(count))
        return found

    @staticmethod
    def _action(span: list[str]) -> str | None:
        """Leaving/entering words win; otherwise the first action word after the noun."""
        actions = [ACTION_WORDS[t] for t in span if t in ACTION_WORDS]
        actions += ["leaving" for a, b in zip(span, span[1:]) if a in OUT_VERBS and b == "out"]
        for strong in ("leaving", "entering"):
            if strong in actions:
                return strong
        return actions[0] if actions else None

    @staticmethod
    def _color(tokens: list[str], i: int) -> str | None:
        # colour right before the noun ("silver sedan", "white delivery van") ...
        for t in reversed(tokens[max(0, i - 2):i]):
            if t in NOUN_TO_LABEL:
                break
            if t in COLORS:
                return "gray" if t == "grey" else t
        # ... or clothing after it ("person in black hoodie", "worker in a yellow vest")
        if i + 1 < len(tokens) and tokens[i + 1] == "in":
            for t in tokens[i + 2:i + 4]:
                if t in COLORS:
                    return "gray" if t == "grey" else t
        return None

    @staticmethod
    def _make(frame: Frame, label: str, color: str | None, make: str | None = None,
              model: str | None = None, action: str | None = None) -> Detection:
        attrs: dict[str, Any] = {"color": color, "color_method": "text" if color else None,
                                 "action": action, "action_source": "text" if action else None}
        if make:
            attrs.update(make=make, model=model, make_model_source="stated_in_description")
        return Detection(frame_id=frame.frame_id, label=label, attributes=attrs, confidence=1.0)


# --- YOLO mode -----------------------------------------------------------------------------

def estimate_color(image: Any, bbox: tuple[int, int, int, int]) -> str | None:
    """Rough dominant colour of the centre of a box (HSV medians). An estimate, not ground truth."""
    import cv2
    import numpy as np

    if image is None:
        return None
    h, w = image.shape[:2]
    x1, y1, x2, y2 = bbox
    # use the middle half of the box to avoid background at the edges
    cx1, cy1 = max(0, x1 + (x2 - x1) // 4), max(0, y1 + (y2 - y1) // 4)
    cx2, cy2 = min(w, x2 - (x2 - x1) // 4), min(h, y2 - (y2 - y1) // 4)
    crop = image[cy1:cy2, cx1:cx2]
    if crop.size == 0:
        return None
    hsv = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV).reshape(-1, 3)
    hue, sat, val = (float(np.median(hsv[:, k])) for k in range(3))
    if val < 50:
        return "black"
    if sat < 40:
        return "white" if val > 200 else "gray"
    for limit, name in [(10, "red"), (22, "orange"), (35, "yellow"), (85, "green"), (130, "blue"), (160, "purple")]:
        if hue < limit:
            return name
    return "red"


class YoloDetector(Detector):
    """Runs YOLO on frame images. Needs `ultralytics` unless a model object is injected (tests)."""

    mode = "yolo"

    def __init__(
        self,
        model_name: str = config.YOLO_MODEL,
        conf_threshold: float = config.YOLO_CONF_THRESHOLD,
        classes: Iterable[str] = config.YOLO_CLASSES,
        model: Any = None,
    ) -> None:
        self.conf_threshold = conf_threshold
        self.classes = set(classes)
        self._prev: list[tuple[int, str, tuple[int, int, int, int]]] = []  # (track_id, label, bbox)
        self._next_id = 1
        if model is not None:
            self.model = model
        else:
            try:
                from ultralytics import YOLO  # heavy import, only in YOLO mode
            except ImportError as exc:
                raise ImportError("YOLO mode needs `pip install ultralytics`.") from exc
            try:
                self.model = YOLO(model_name)
            except Exception as exc:
                raise RuntimeError(f"Could not load YOLO model {model_name!r}: {exc}") from exc

    def detect(self, frame: Frame) -> list[Detection]:
        if frame.image is None:
            raise ValueError(f"Frame {frame.frame_id} has no image; YOLO mode needs video frames.")
        try:
            result = self.model.predict(frame.image, conf=self.conf_threshold, verbose=False)[0]
        except Exception as exc:
            log.error("YOLO failed on frame %s: %s", frame.frame_id, exc)
            return []

        found: list[Detection] = []
        for box in result.boxes:
            label = result.names[int(box.cls[0])]
            if label not in self.classes:
                continue
            x1, y1, x2, y2 = (int(round(v)) for v in box.xyxy[0].tolist())
            found.append(Detection(
                frame_id=frame.frame_id,
                label=label,
                confidence=round(float(box.conf[0]), 3),
                bbox=(x1, y1, x2, y2),
                attributes={"color": estimate_color(frame.image, (x1, y1, x2, y2)),
                            "color_method": "hsv_estimate"},
            ))
        self._assign_tracks(found)
        if not found:
            log.debug("No objects in frame %s", frame.frame_id)
        return found

    def _assign_tracks(self, found: list[Detection]) -> None:
        """Minimal IoU tracker: same label and enough box overlap with the previous frame -> same track id.
        Gives the context manager stable identities (colour estimates flicker between frames)."""
        unused = list(self._prev)
        current = []
        for det in sorted(found, key=lambda d: -d.confidence):
            best = max(((iou(det.bbox, box), tid, lab, box) for tid, lab, box in unused if lab == det.label),
                       default=None)
            if best and best[0] >= config.IOU_TRACK_THRESHOLD:
                det.track_id = best[1]
                unused.remove((best[1], best[2], best[3]))
            else:
                det.track_id, self._next_id = self._next_id, self._next_id + 1
            current.append((det.track_id, det.label, det.bbox))
        self._prev = current


def iou(a: tuple[int, int, int, int] | None, b: tuple[int, int, int, int] | None) -> float:
    if not a or not b:
        return 0.0
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def get_detector(mode: str = config.DETECTION_MODE, **kwargs: Any) -> Detector:
    if mode == "simulated":
        return SimulatedDetector()
    if mode == "yolo":
        return YoloDetector(**kwargs)
    raise ValueError(f"Unknown DETECTION_MODE: {mode!r} (use 'simulated' or 'yolo')")


class RecordedDetector(Detector):
    """Replays YOLO results saved earlier, so the cloud demo shows real-video output without torch."""

    mode = "yolo"

    def __init__(self, by_frame: dict[int, list[Detection]]) -> None:
        self.by_frame = by_frame

    def detect(self, frame: Frame) -> list[Detection]:
        return list(self.by_frame.get(frame.frame_id, []))


# --- Structured output ---------------------------------------------------------------------

def detection_record(frame: Frame, detections: list[Detection], mode: str) -> dict[str, Any]:
    """One JSON-ready record per frame; frames with no objects are kept, with an empty list."""
    return {
        "frame_id": frame.frame_id,
        "ts": frame.ts,
        "frame_number": frame.frame_number,
        "video_time_s": frame.video_time_s,
        "image_path": frame.image_path,
        "mode": mode,
        "object_count": len(detections),
        "no_objects": not detections,
        "detections": [{k: v for k, v in asdict(d).items() if k != "frame_id"} for d in detections],
    }


def run_detection(frames: Iterable[Frame], detector: Detector) -> list[dict[str, Any]]:
    records = [detection_record(f, detector.detect(f), detector.mode) for f in frames]
    empty = sum(r["no_objects"] for r in records)
    log.info("%s detection: %d frames, %d with no objects", detector.mode, len(records), empty)
    return records


def save_records(records: list[dict[str, Any]], path: Path | str) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, indent=2) + "\n", encoding="utf-8")
    return path


def main(argv: list[str] | None = None) -> None:
    from modules.video_processor import OpenCVVideoSource, SimulatedVideoSource

    p = argparse.ArgumentParser(description="Run AeroSentinel detection and save structured output.")
    p.add_argument("--mode", choices=["simulated", "yolo"], default=config.DETECTION_MODE)
    p.add_argument("--scenario", default=str(config.SCENARIO_DIR / "aerosentinel_day.json"))
    p.add_argument("--video", help="video file (yolo mode)")
    p.add_argument("--every", type=float, default=config.FRAME_SAMPLE_EVERY_S, help="seconds between frames")
    p.add_argument("--out", help="output JSON path")
    a = p.parse_args(argv)

    if a.mode == "simulated":
        frames = SimulatedVideoSource(Path(a.scenario)).frames()
        out = a.out or config.DETECTIONS_DIR / f"{Path(a.scenario).stem}_simulated.json"
    else:
        if not a.video:
            p.error("--video is required in yolo mode")
        stem = Path(a.video).stem
        frames = OpenCVVideoSource(a.video, sample_every_s=a.every, save_dir=config.VIDEO_FRAMES_DIR / stem).frames()
        out = a.out or config.DETECTIONS_DIR / f"{stem}_yolo.json"
    print(f"Saved {save_records(run_detection(frames, get_detector(a.mode)), out)}")


if __name__ == "__main__":
    main()
