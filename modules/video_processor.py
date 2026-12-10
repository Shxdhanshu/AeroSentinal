"""[1] Video processing: yields Frame objects from a scenario file (simulated) or a real video (OpenCV)."""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import config
from modules.logger import get_logger
from modules.models import Frame

log = get_logger(__name__)


class SimulatedVideoSource:
    """Reads text frame descriptions from a scenario JSON file."""

    def __init__(self, scenario_path: Path) -> None:
        self.scenario_path = Path(scenario_path)

    def load(self) -> dict:
        if not self.scenario_path.exists():
            raise FileNotFoundError(f"Scenario not found: {self.scenario_path}")
        try:
            return json.loads(self.scenario_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid scenario JSON in {self.scenario_path}: {exc}") from exc

    def frames(self) -> Iterator[Frame]:
        for raw in self.load().get("frames", []):
            yield Frame(frame_id=raw["frame_id"], ts=raw["ts"], description=raw["description"])


class OpenCVVideoSource:
    """Reads a real video with OpenCV and keeps one frame every `sample_every_s` seconds."""

    def __init__(
        self,
        video_path: Path | str,
        sample_every_s: float = config.FRAME_SAMPLE_EVERY_S,
        max_frames: int = config.VIDEO_MAX_FRAMES,
        start_time: str = config.VIDEO_START_TIME,
        save_dir: Path | str | None = None,
    ) -> None:
        if sample_every_s <= 0:
            raise ValueError("sample_every_s must be > 0")
        if max_frames <= 0:
            raise ValueError("max_frames must be > 0")
        from modules.telemetry import parse_ts  # validates HH:MM:SS

        self.video_path = Path(video_path)
        self.sample_every_s = sample_every_s
        self.max_frames = max_frames
        self.start_s = parse_ts(start_time)
        self.save_dir = Path(save_dir) if save_dir else None
        self.fps: float = 0.0
        self.total_frames: int = 0

    def _open(self):
        import cv2

        if not self.video_path.exists():
            raise FileNotFoundError(f"Video not found: {self.video_path}")
        cap = cv2.VideoCapture(str(self.video_path))
        if not cap.isOpened():
            raise ValueError(f"OpenCV could not open video: {self.video_path}")
        self.fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        if self.fps <= 0:
            log.warning("Video has no FPS metadata; assuming 30 fps")
            self.fps = 30.0
        self.total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        return cap

    def frames(self) -> Iterator[Frame]:
        import cv2

        from modules.telemetry import format_ts

        cap = self._open()
        step = max(1, round(self.fps * self.sample_every_s))
        log.info("Reading %s: %.1f fps, %d frames, keeping every %d", self.video_path.name,
                 self.fps, self.total_frames, step)
        if self.save_dir:
            self.save_dir.mkdir(parents=True, exist_ok=True)

        kept, frame_number = 0, 0
        try:
            while kept < self.max_frames:
                ok, image = cap.read()
                if not ok:
                    break  # end of video (or unreadable frame at the end)
                if frame_number % step == 0:
                    video_time_s = round(frame_number / self.fps, 3)
                    image_path = None
                    if self.save_dir:
                        image_path = str(self.save_dir / f"frame_{frame_number:06d}.jpg")
                        if not cv2.imwrite(image_path, image):
                            log.warning("Could not save %s", image_path)
                            image_path = None
                    kept += 1
                    yield Frame(
                        frame_id=kept,
                        ts=format_ts(self.start_s + int(video_time_s)),
                        image_path=image_path,
                        source="video",
                        frame_number=frame_number,
                        video_time_s=video_time_s,
                        image=image,
                    )
                frame_number += 1
        finally:
            cap.release()
        if kept == 0:
            log.warning("No frames could be read from %s", self.video_path)
