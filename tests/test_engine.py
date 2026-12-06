"""Engine tests: compositor, project persistence, and full export using synthetic recordings."""
import json
import subprocess

import cv2
import numpy as np
import pytest
import soundfile as sf

from studiocast.editor.compositor import compose_frame, zoom_state
from studiocast.editor.exporter import export_project
from studiocast.editor.media import VideoReader
from studiocast.editor.project import (CameraLayoutChange, Project, TextOverlay, ZoomSegment,
                                       auto_zoom_from_clicks, load_cursor_track)
from studiocast.recorder.ffmpeg import VideoWriter, ffmpeg_exe

FPS = 30
DUR = 3.0


@pytest.fixture()
def project(tmp_path):
    # screen: 640x400 grey with a moving red square
    w = VideoWriter(tmp_path / "screen.mp4", 640, 400, FPS)
    for i in range(int(DUR * FPS)):
        f = np.full((400, 640, 3), 200, np.uint8)
        x = 20 + i * 5
        f[150:250, x:x + 100] = (0, 0, 255)
        w.write(f)
    w.close()
    # camera: 320x240 green
    w = VideoWriter(tmp_path / "camera.mp4", 320, 240, FPS)
    for _ in range(int(DUR * FPS)):
        w.write(np.full((240, 320, 3), (0, 180, 0), np.uint8))
    w.close()
    # audio: 440Hz sine
    sr = 48000
    tt = np.arange(int(sr * DUR)) / sr
    sf.write(tmp_path / "audio.wav", 0.3 * np.sin(2 * np.pi * 440 * tt), sr)
    # cursor track with one click
    (tmp_path / "cursor.json").write_text(json.dumps({
        "points": [[0.0, 0.1, 0.1], [1.0, 0.5, 0.5], [2.0, 0.9, 0.9]],
        "clicks": [[1.0, 0.5, 0.5]]}))
    p = Project(folder=str(tmp_path), fps=FPS, duration=DUR)
    p.export.width, p.export.height = 640, 360
    p.save()
    return p


def test_project_roundtrip(project):
    project.zooms.append(ZoomSegment(0.5, 1.5, 2.0, 0.3, 0.4))
    project.texts.append(TextOverlay(0.0, 1.0, "Hello"))
    project.layout_changes.append(CameraLayoutChange(2.0, "side"))
    project.background.kind = "solid"
    project.save()
    p2 = Project.load(project.folder)
    assert p2.zooms[0].cx == 0.3 and p2.texts[0].text == "Hello"
    assert p2.background.kind == "solid" and p2.layout_changes[0].mode == "side"
    assert p2.camera_mode_at(1.0) == "overlay" and p2.camera_mode_at(2.5) == "side"


def test_zoom_easing(project):
    project.zooms = [ZoomSegment(1.0, 2.0, 2.0, 0.25, 0.25)]
    assert zoom_state(project, 0.5, [])[0] == 1.0
    assert zoom_state(project, 1.5, [])[0] == pytest.approx(2.0)
    s_mid_ramp = zoom_state(project, 1.1, [])[0]
    assert 1.0 < s_mid_ramp < 2.0


def test_compose_modes(project):
    screen = np.full((400, 640, 3), 200, np.uint8)
    cam = np.full((240, 320, 3), (0, 180, 0), np.uint8)
    for mode in ("overlay", "side", "camera_only", "screen_only"):
        project.camera.mode = mode
        for shape in ("circle", "rounded", "square"):
            project.camera.shape = shape
            out = compose_frame(project, screen, cam, 1.0, 640, 360, load_cursor_track(project))
            assert out.shape == (360, 640, 3) and out.dtype == np.uint8
    # overlay bubble at bottom-right should contain green camera pixels
    project.camera.mode, project.camera.shape = "overlay", "square"
    out = compose_frame(project, screen, cam, 1.0, 640, 360)
    d = int(360 * project.camera.size)
    patch = out[360 - d:, 640 - d:]
    assert (patch[..., 1] > 150).mean() > 0.3
    # camera_only fills the middle with green
    project.camera.mode = "camera_only"
    out = compose_frame(project, screen, cam, 1.0, 640, 360)
    assert out[180, 320, 1] > 150 and out[180, 320, 2] < 60


def test_background_and_text(project):
    screen = np.full((400, 640, 3), 200, np.uint8)
    project.background.kind = "solid"
    project.background.color1 = "#0000ff"   # red in RGB hex -> BGR (255,0,0)? no: #0000ff is blue
    out = compose_frame(project, screen, None, 0.0, 640, 360)
    assert tuple(out[2, 2]) == (255, 0, 0)  # BGR blue in the padding area
    project.texts = [TextOverlay(0.0, 2.0, "Hello World", x=0.5, y=0.5, size=80, color="#ff0000", background=False)]
    with_text = compose_frame(project, screen, None, 1.0, 640, 360)
    without = compose_frame(project, screen, None, 2.5, 640, 360)
    diff = np.abs(with_text.astype(int) - without.astype(int)).sum(axis=2)
    assert (diff > 100).sum() > 200


def test_zoom_changes_pixels(project):
    screen = np.zeros((400, 640, 3), np.uint8)
    screen[:, 320:] = 255
    project.background.padding = 0
    project.zooms = [ZoomSegment(0.0, 3.0, 2.0, 0.75, 0.5)]
    out = compose_frame(project, screen, None, 1.5, 640, 360)
    # zoomed into the white half: the whole visible screen area is white
    assert out[180, 100].mean() > 200


def test_auto_zoom(project):
    segs = auto_zoom_from_clicks(project)
    assert len(segs) == 1 and segs[0].start < 1.0 < segs[0].end and segs[0].follow_cursor


def test_full_export(project, tmp_path):
    project.zooms = [ZoomSegment(0.5, 2.0, 1.8, 0.5, 0.5)]
    project.texts = [TextOverlay(0.0, 1.5, "Demo")]
    project.layout_changes = [CameraLayoutChange(2.0, "side")]
    project.trim_start, project.trim_end = 0.5, 2.5
    out = export_project(project, tmp_path / "out.mp4")
    r = VideoReader(out)
    assert (r.width, r.height) == (640, 360)
    assert abs(r.duration - 2.0) < 0.2
    r.close()
    info = subprocess.run([ffmpeg_exe(), "-i", str(out)], capture_output=True, text=True).stderr
    assert "Audio: aac" in info and "Video: h264" in info
