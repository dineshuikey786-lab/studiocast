"""Engine tests: compositor, project persistence, time map, audio, AI helpers and full export."""
import json
import subprocess

import numpy as np
import pytest
import soundfile as sf

from studiocast.editor import ai
from studiocast.editor.audio import render_audio, voice_filters
from studiocast.editor.compositor import RenderContext, compose_frame, tilt_quad, zoom_state
from studiocast.editor.exporter import export_project
from studiocast.editor.media import VideoReader
from studiocast.editor.project import (Annotation, Caption, CameraLayoutChange, Project, Range, SpeedSegment,
                                       TextOverlay, Word, ZoomSegment)
from studiocast.editor.timemap import TimeMap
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
    # audio: 440Hz tone with a 1s silence in the middle
    sr = 48000
    tt = np.arange(int(sr * DUR)) / sr
    a = 0.3 * np.sin(2 * np.pi * 440 * tt)
    a[int(sr * 1.0):int(sr * 2.0)] = 0
    sf.write(tmp_path / "audio.wav", a, sr)
    sf.write(tmp_path / "system.wav", 0.1 * np.sin(2 * np.pi * 220 * tt[: sr * 2]), sr)  # shorter on purpose
    (tmp_path / "cursor.json").write_text(json.dumps({
        "points": [[0.0, 0.1, 0.1], [1.0, 0.5, 0.5], [2.0, 0.9, 0.9]],
        "clicks": [[1.0, 0.5, 0.5]]}))
    (tmp_path / "keys.json").write_text(json.dumps({
        "shortcuts": [[0.5, "Ctrl+C"], [2.2, "Ctrl+Shift+P"]],
        "typing": [1.2 + i * 0.15 for i in range(10)]}))
    p = Project(folder=str(tmp_path), fps=FPS, duration=DUR)
    p.export.width, p.export.height = 640, 360
    p.save()
    return p


def test_project_roundtrip(project):
    project.zooms.append(ZoomSegment(0.5, 1.5, 2.0, 0.3, 0.4))
    project.texts.append(TextOverlay(0.0, 1.0, "Hello"))
    project.layout_changes.append(CameraLayoutChange(2.0, "side"))
    project.annotations.append(Annotation(0.0, 1.0, "blur"))
    project.captions.append(Caption(0.0, 1.0, "hi there", [Word(0.0, 0.4, "hi"), Word(0.5, 1.0, "there")]))
    project.cuts.append(Range(1.0, 1.5, "pause"))
    project.speeds.append(SpeedSegment(2.0, 2.5, 3.0))
    project.background.kind = "solid"
    project.save()
    p2 = Project.load(project.folder)
    assert p2.zooms[0].cx == 0.3 and p2.texts[0].text == "Hello"
    assert p2.annotations[0].kind == "blur" and p2.captions[0].words[1].text == "there"
    assert p2.cuts[0].reason == "pause" and p2.speeds[0].speed == 3.0
    assert p2.background.kind == "solid" and p2.layout_changes[0].mode == "side"
    assert p2.camera_mode_at(1.0) == "overlay" and p2.camera_mode_at(2.5) == "side"


def test_load_old_project_format(tmp_path):
    (tmp_path / "project.json").write_text(json.dumps({"duration": 5, "show_cursor_highlight": False,
                                                       "unknown_future_key": 1, "camera": {"mode": "side"}}))
    p = Project.load(tmp_path)
    assert p.cursor.highlight == "none" and p.camera.mode == "side" and p.duration == 5


def test_timemap(project):
    project.trim_start = 0.2
    project.cuts = [Range(1.0, 1.5), Range(1.4, 1.6)]           # overlapping -> merged
    project.speeds = [SpeedSegment(2.0, 3.0, 2.0)]
    tm = TimeMap(project)
    # kept: 0.2-1.0 (0.8s), 1.6-2.0 (0.4s), 2.0-3.0 at 2x (0.5s)
    assert tm.duration == pytest.approx(1.7, abs=1e-6)
    assert tm.out_to_src(0.0) == pytest.approx(0.2)
    assert tm.out_to_src(0.8) == pytest.approx(1.6)
    assert tm.out_to_src(1.45) == pytest.approx(2.5)
    assert tm.src_to_out(1.2) == pytest.approx(0.8)               # inside cut -> next piece
    assert tm.next_kept(1.2) == pytest.approx(1.6)


def test_zoom_easing(project):
    project.zooms = [ZoomSegment(1.0, 2.0, 2.0, 0.25, 0.25)]
    assert zoom_state(project, 0.5)[0] == 1.0
    assert zoom_state(project, 1.5)[0] == pytest.approx(2.0)
    assert 1.0 < zoom_state(project, 1.1)[0] < 2.0


def test_compose_modes(project):
    screen = np.full((400, 640, 3), 200, np.uint8)
    cam = np.full((240, 320, 3), (0, 180, 0), np.uint8)
    ctx = RenderContext(project)
    for mode in ("overlay", "side", "camera_only", "screen_only"):
        project.camera.mode = mode
        for shape in ("circle", "rounded", "square"):
            project.camera.shape = shape
            out = compose_frame(project, screen, cam, 1.0, 640, 360, ctx)
            assert out.shape == (360, 640, 3) and out.dtype == np.uint8
    project.camera.mode, project.camera.shape = "overlay", "square"
    project.dynamic.avoid_cursor = False
    out = compose_frame(project, screen, cam, 0.2, 640, 360, ctx)
    d = int(360 * project.camera.size)
    assert (out[360 - d:, 640 - d:][..., 1] > 150).mean() > 0.3
    project.camera.mode = "camera_only"
    out = compose_frame(project, screen, cam, 1.0, 640, 360, ctx)
    assert out[180, 320, 1] > 150 and out[180, 320, 2] < 60


def test_background_and_text(project):
    screen = np.full((400, 640, 3), 200, np.uint8)
    project.background.kind = "solid"
    project.background.color1 = "#0000ff"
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
    assert out[180, 100].mean() > 200


def test_annotations(project):
    screen = np.zeros((400, 640, 3), np.uint8)
    screen[::8] = 255                                   # stripes so blur is measurable
    project.background.padding = 0
    project.cursor.style = "hidden"
    project.cursor.highlight = "none"
    base = compose_frame(project, screen, None, 2.9, 640, 360)
    for kind in ("arrow", "rect", "ellipse", "callout", "spotlight", "blur", "pixelate", "highlight"):
        project.annotations = [Annotation(0.0, 3.0, kind, 0.2, 0.2, 0.6, 0.6, text="Hi")]
        out = compose_frame(project, screen, None, 1.5, 640, 360)
        assert np.abs(out.astype(int) - base.astype(int)).sum() > 1000, kind
    # blur removes stripe contrast inside the box
    project.annotations = [Annotation(0.0, 3.0, "blur", 0.2, 0.2, 0.6, 0.6, strength=1.0)]
    out = compose_frame(project, screen, None, 1.5, 640, 360)
    assert out[120:200, 200:300].std() < base[120:200, 200:300].std() * 0.5


def test_3d_motion_and_cursor(project):
    screen = np.full((400, 640, 3), 200, np.uint8)
    q = tilt_quad(0, 0, 640, 400, 8, -10)
    assert q.shape == (4, 2) and not np.allclose(q, [[0, 0], [640, 0], [640, 400], [0, 400]], atol=2)
    flat = compose_frame(project, screen, None, 1.0, 640, 360)
    project.motion.enabled = True
    project.motion.intensity = 1.0
    tilted = compose_frame(project, screen, None, 2.0, 640, 360)
    assert np.abs(tilted.astype(int) - flat.astype(int)).sum() > 10000
    ctx = RenderContext(project)
    assert ctx.cursor(1.0) is not None and ctx.cursor_opacity(1.0) > 0.9


def test_keystrokes_and_captions(project):
    screen = np.full((400, 640, 3), 200, np.uint8)
    ctx = RenderContext(project)
    a = compose_frame(project, screen, None, 0.7, 640, 360, ctx)   # Ctrl+C visible
    project.keystrokes.show = False
    b = compose_frame(project, screen, None, 0.7, 640, 360, ctx)
    assert np.abs(a.astype(int) - b.astype(int)).sum() > 5000
    project.captions = [Caption(0.0, 2.0, "hello world", [Word(0.0, 0.5, "hello"), Word(0.6, 1.2, "world")])]
    c = compose_frame(project, screen, None, 1.0, 640, 360, ctx)
    assert np.abs(c.astype(int) - b.astype(int)).sum() > 5000


def test_layout_crossfade(project):
    screen = np.full((400, 640, 3), 200, np.uint8)
    cam = np.full((240, 320, 3), (0, 180, 0), np.uint8)
    project.layout_changes = [CameraLayoutChange(1.0, "camera_only")]
    project.dynamic.transition = 0.4
    a = compose_frame(project, screen, cam, 0.9, 640, 360)
    mid = compose_frame(project, screen, cam, 1.2, 640, 360)
    b = compose_frame(project, screen, cam, 1.6, 640, 360)
    assert 0 < np.abs(mid.astype(int) - a.astype(int)).sum() < np.abs(b.astype(int) - a.astype(int)).sum()


def test_camera_background(project, tmp_path):
    from studiocast.editor.compositor import apply_camera_background
    cam = np.full((240, 320, 3), 100, np.uint8)
    mask = np.zeros((120, 160, 3), np.uint8)
    mask[30:90, 50:110] = 255
    project.camera.bg_effect = "color"
    project.camera.bg_color = "#ff0000"
    out = apply_camera_background(cam, mask, project)
    assert tuple(out[5, 5]) == (0, 0, 255) and tuple(out[120, 160]) == (100, 100, 100)


def test_ai_helpers(project):
    pauses = ai.detect_pauses(project, min_pause=0.6, keep_activity=False)
    assert len(pauses) == 1 and 1.0 < pauses[0].start < 1.3 and 1.7 < pauses[0].end < 2.0
    # typing at 1.2..2.55 overlaps the pause -> kept when keep_activity
    assert ai.detect_pauses(project, min_pause=0.6, keep_activity=True) == []
    transcript = {"segments": [{"start": 0, "end": 4, "text": "Hello um world. Next uh thing", "words": [
        [0.0, 0.4, "Hello"], [0.9, 0.9, "um,"], [1.3, 1.7, "world."], [2.0, 2.3, "Next"],
        [2.6, 2.6, "uh"], [3.0, 3.4, "thing"]]}]}
    fillers = ai.detect_fillers(transcript)
    assert [(round(f.start, 2), round(f.end, 2)) for f in fillers] == [(0.44, 1.26), (2.34, 2.96)]
    caps = ai.make_captions(transcript)
    assert caps[0].text == "Hello world." and caps[1].text == "Next thing"
    srt = ai.captions_to_srt(caps)
    assert "00:00:00,000 --> 00:00:01,700" in srt
    assert ai.typing_sections([1.2 + i * 0.15 for i in range(10)]) == [(1.2, pytest.approx(2.55))]
    zooms = ai.auto_zoom(project)
    assert len(zooms) == 1 and zooms[0].start < 1.0 and zooms[0].end > 2.55   # click + typing merged
    assert ai.speed_up_typing(project, 3.0)[0].speed == 3.0


def test_audio_pipeline(project, tmp_path):
    project.audio.noise_reduction = "ai"
    project.audio.voice_enhance = True
    project.audio.reduce_breaths = True
    assert any("arnndn" in f for f in voice_filters(project.audio))
    project.cuts = [Range(1.0, 2.0)]
    project.speeds = [SpeedSegment(2.0, 3.0, 2.0)]
    out = render_audio(project, tmp_path / "mix.wav")
    data, sr = sf.read(out)
    assert sr == 48000 and data.ndim == 2
    assert abs(len(data) / sr - TimeMap(project).duration) < 0.1    # 1.0 + 0.5 = 1.5s


def test_full_export(project, tmp_path):
    project.zooms = [ZoomSegment(0.5, 2.0, 1.8, 0.5, 0.5, follow_cursor=True)]
    project.texts = [TextOverlay(0.0, 1.5, "Demo")]
    project.annotations = [Annotation(0.2, 2.5, "arrow")]
    project.layout_changes = [CameraLayoutChange(2.0, "side")]
    project.captions = [Caption(0.0, 1.0, "hello world")]
    project.motion.enabled = True
    project.trim_start, project.trim_end = 0.5, 2.8
    project.cuts = [Range(1.0, 1.3)]
    project.speeds = [SpeedSegment(2.0, 2.8, 2.0)]
    project.audio.noise_reduction = "standard"
    out = export_project(project, tmp_path / "out.mp4")
    expected = TimeMap(project).duration           # 0.5 + 0.7 + 0.4 = 1.6
    r = VideoReader(out)
    assert (r.width, r.height) == (640, 360)
    assert abs(r.duration - expected) < 0.15
    r.close()
    info = subprocess.run([ffmpeg_exe(), "-i", str(out)], capture_output=True, text=True).stderr
    assert "Audio: aac" in info and "Video: h264" in info
    assert (tmp_path / "out.srt").read_text().startswith("1\n00:00:00,000")


def test_gif_and_mp3_export(project, tmp_path):
    project.export.format = "gif"
    project.export.gif_width = 320
    project.export.gif_fps = 10
    gif = export_project(project, tmp_path / "out.gif")
    data = gif.read_bytes()
    assert data[:6] in (b"GIF89a", b"GIF87a") and len(data) > 1000
    project.export.format = "mp3"
    mp3 = export_project(project, tmp_path / "out.mp3")
    head = mp3.read_bytes()[:3]
    assert head == b"ID3" or head[0] == 0xFF
