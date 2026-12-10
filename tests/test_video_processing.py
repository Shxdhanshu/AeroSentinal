"""Video mode, part 1: OpenCV frame extraction (no YOLO needed)."""
import cv2
import numpy as np
import pytest

from modules.video_processor import OpenCVVideoSource

FPS = 10


@pytest.fixture
def video(tmp_path):
    """5-second synthetic video at 10 fps (50 frames)."""
    path = tmp_path / "clip.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (160, 120))
    for i in range(50):
        writer.write(np.full((120, 160, 3), i * 5 % 255, np.uint8))
    writer.release()
    return path


def test_extracts_one_frame_per_interval(video):
    frames = list(OpenCVVideoSource(video, sample_every_s=1.0).frames())
    assert [f.frame_number for f in frames] == [0, 10, 20, 30, 40]
    assert [f.video_time_s for f in frames] == [0.0, 1.0, 2.0, 3.0, 4.0]


def test_interval_is_configurable(video):
    frames = list(OpenCVVideoSource(video, sample_every_s=0.5).frames())
    assert [f.frame_number for f in frames][:3] == [0, 5, 10] and len(frames) == 10


def test_frame_ids_timestamps_and_images(video):
    frames = list(OpenCVVideoSource(video, sample_every_s=2.0, start_time="23:59:59").frames())
    assert [f.frame_id for f in frames] == [1, 2, 3]
    assert [f.ts for f in frames] == ["23:59:59", "00:00:01", "00:00:03"]  # wraps past midnight
    assert all(f.source == "video" and f.image.shape == (120, 160, 3) for f in frames)


def test_max_frames_limit(video):
    assert len(list(OpenCVVideoSource(video, sample_every_s=0.1, max_frames=7).frames())) == 7


def test_saves_frame_images(video, tmp_path):
    out = tmp_path / "frames"
    frames = list(OpenCVVideoSource(video, sample_every_s=1.0, save_dir=out).frames())
    assert all(f.image_path and (out / f"frame_{f.frame_number:06d}.jpg").exists() for f in frames)


def test_missing_video_raises(tmp_path):
    with pytest.raises(FileNotFoundError):
        list(OpenCVVideoSource(tmp_path / "nope.mp4").frames())


def test_unreadable_video_raises(tmp_path):
    bad = tmp_path / "bad.mp4"
    bad.write_text("not a video")
    with pytest.raises(ValueError):
        list(OpenCVVideoSource(bad).frames())


@pytest.mark.parametrize("kwargs", [{"sample_every_s": 0}, {"max_frames": 0}, {"start_time": "bad"}])
def test_bad_settings_rejected(tmp_path, kwargs):
    with pytest.raises(ValueError):
        OpenCVVideoSource(tmp_path / "x.mp4", **kwargs)
