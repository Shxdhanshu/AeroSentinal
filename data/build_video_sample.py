"""Record a real YOLO run on data/videos/sample_property.mp4 for the cloud demo (needs ultralytics locally).

Writes data/samples/video_sample.json and copies the sampled frames to data/samples/video_frames/.
The deployed app replays these detections through the normal context + alert logic.
Run from the project root:  python -m data.build_video_sample
"""
from __future__ import annotations

import shutil
from pathlib import Path

import config
from modules.pipeline import record_video_sample, relative_to_root, run_video_analysis

OUT_DIR = config.DATA_DIR / "samples"
ZONE, START = config.VIDEO_ZONE, config.VIDEO_START_TIME


def main() -> None:
    frames_dir = OUT_DIR / "video_frames"
    frames_dir.mkdir(parents=True, exist_ok=True)
    result = run_video_analysis(config.DATA_DIR / "videos" / "sample_property.mp4", zone=ZONE, start_time=START)
    for r in result.frames:  # move frame images next to the sample so they are committed with it
        src = config.ROOT_DIR / r.frame.image_path
        dst = frames_dir / Path(r.frame.image_path).name
        shutil.copyfile(src, dst)
        r.frame.image_path = relative_to_root(str(dst))
    record_video_sample(result, OUT_DIR / "video_sample.json", ZONE, START)
    print(f"Recorded {len(result.frames)} frames, {sum(len(r.detections) for r in result.frames)} detections, "
          f"{len(result.context.events)} events, {len(result.alerts.alerts)} alerts")


if __name__ == "__main__":
    main()
