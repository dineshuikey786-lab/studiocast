# StudioCast

A native Windows screen recorder that combines Loom-style recording (screen, webcam bubble, mic) with Screen Studio and FocuSee-style editing (auto zoom, 3D motion, annotations, AI captions and audio clean-up, smart cuts). It's written in Python with PySide6 (Qt).

## Features

**Recording (one take)**
- Record a **full display**, a **custom area** (drag to select), **one window**, or **camera only**.
- Records the screen, webcam, microphone, and **system sound** (WASAPI loopback) on one shared clock, so they stay in sync.
- **Global hotkeys** that work from any app: **Alt+Shift+R** start/stop, **Alt+Shift+P** pause/resume.
- Remembers your last devices and settings.
- Draggable round webcam bubble while you record. Scroll on it to resize. It is hidden from the screen capture and added back in the editor, so you can restyle or move it afterwards.
- Floating control bar with a timer, mic level meter, **pause/resume**, stop, and discard. 3-2-1 countdown, 30 or 60 fps.
- Records the cursor, mouse clicks, **keyboard shortcuts**, and *when* you type.

**Auto pan & zoom, 3D motion**
- **Automatic zoom** from your clicks and typing, with smooth eased transitions and no keyframing. Nearby events are merged into one smooth move.
- The zoom follows a smoothed cursor path, so panning looks like a camera operator, not a jittery crop.
- **3D motion**: the screen tilts in perspective toward the cursor. This is damped while zoomed in.
- Manual zoom segments are still available. Click or drag on the preview to choose the focus.

**Cursor effects**
- Smoothed cursor movement, larger cursor, arrow or dot style, a highlight halo or ring, click ripples, and auto-hide when the mouse is idle.

**Dynamic layout**
- Camera bubble (any corner, circle/rounded/square), side-by-side, camera only, or screen only. **Layout switches** cross-fade part-way through the video.
- The bubble moves out of the cursor's way and shrinks while zoomed in. Optional full-camera intro and outro.
- **Webcam background blur or replace** (colour or image) without a green screen, using on-device segmentation.

**Annotation suite**
- Arrows, boxes, circles, callouts, spotlights, blur, pixelate, and highlights. Draw them on the preview, stack as many as you like, and they stay attached to the screen content when zooming.
- Text titles with fade in/out. Keyboard shortcut badges (for example `Ctrl + S`) shown automatically.

**AI audio and smart editing** (runs on your PC, no cloud)
- **AI noise reduction** (RNNoise neural model, plus an FFT denoiser) for hum, fans, and wind.
- **Voice enhancement**: breath and mouth-noise reduction, and a "studio sound" EQ/de-esser/compressor chain, with loudness normalised to -16 LUFS.
- **Smart Cut**: remove awkward pauses or filler words ("um", "uh", "ah", "euh") with one click.
- **Subtitles**: speech recognition with Whisper (99 languages, including English, French, Swedish, Hindi, …) with word-by-word highlight. Captions can be edited, burned into the video, or saved as `.srt`.
- **Typing speed-up**: detects typing sections and speeds them up (2×–8×) with one click. Manual trim, cuts, and speed changes are also available.

**Editor and export**
- **Wallpaper / background**: gradients, solids, or your own image, plus padding, rounded corners, and a shadow.
- Timeline with rows for cuts/speed, zoom, annotations, text, captions, and camera. Ctrl+wheel zooms the timeline.
- Undo/redo, autosave, and playback that skips cuts and follows speed changes, with processed audio.
- **Export** to MP4 (H.264 + AAC) at 1080p, 720p, or 4K, 9:16 vertical, 1:1 square, or 4:3, to an **animated GIF**, or to **MP3** (audio only).

## Install on Windows

**Easiest: the portable app (no Python needed).** Unzip `StudioCast-Windows-x64.zip` anywhere, for example `C:\StudioCast`, and double-click **`StudioCast.exe`**.
- Run **`Create shortcuts.bat`** once to add StudioCast to the Start menu and desktop.
- If SmartScreen says "Windows protected your PC", click **More info → Run anyway**. The launcher isn't code-signed.
- If something goes wrong, **`StudioCast (debug console).bat`** shows the error messages.

To build that portable folder yourself, on any OS with Python 3.10+:

```bash
pip install uv zstandard
```

```bash
python packaging/build_portable.py
```

The output goes to `dist/StudioCast-Windows-x64/` and `dist/StudioCast-Windows-x64.zip`. Add `--no-ai` for a smaller build without captions and background removal. The `StudioCast.exe` launcher is compiled with mingw-w64 when available; otherwise `StudioCast.bat` does the same job. `packaging/check_dlls.py` statically checks that every DLL the build needs is present.

**From source:** double-click **`run_windows.bat`**. It installs Python 3.11 with winget if needed, sets everything up on the first run (a few minutes), and starts the app. To do it by hand:

```bash
python -m venv .venv
```

```bash
.venv\Scripts\activate
```

```bash
pip install -r requirements.txt
```

```bash
python run.py
```

On GitHub, `.github/workflows/windows.yml` runs the tests on Windows and builds the portable app on every push.

**AI features** (`faster-whisper` for captions/filler words and `mediapipe` for background blur) are in `requirements.txt`. If one fails to install, the rest of the app still works, and that button tells you what to install. `faster-whisper` is skipped automatically on Windows on ARM and on Python 3.15+, where its dependencies have no builds yet; use 64-bit (x64) Python 3.11–3.14 if you need captions. The first time you generate captions, the speech model downloads once (about 75 MB–1.5 GB depending on the accuracy you choose). Captions use the NVIDIA GPU if CUDA is present, otherwise the CPU.

`build_windows.bat` is an alternative PyInstaller build that you run on Windows.

Recordings are saved to `Videos\StudioCast\Recording <date>\`. Each folder holds `screen.mp4`, `camera.mp4`, `audio.wav`, `system.wav`, `cursor.json`, `keys.json`, `transcript.json`, and `project.json` (your edits). The originals are never modified.

## Shortcuts

| Key | Action |
|---|---|
| Alt+Shift+R | Start / stop recording (global) |
| Alt+Shift+P | Pause / resume recording (global) |
| Space | Play / pause |
| ← / → | Step one frame |
| Delete | Delete the selected item |
| Ctrl+Z / Ctrl+Y | Undo / redo |

## Project layout

```
studiocast/
  app.py                 entry point (enables DPI awareness, starts Qt)
  recorder/
    session.py           RecordingClock (pausable), ScreenRecorder (mss), CameraSource (OpenCV),
                         AudioRecorder (sounddevice), CursorSampler (Win32), RecordingSession
    ffmpeg.py            VideoWriter that pipes raw frames into the bundled ffmpeg
    devices.py           display / camera / microphone discovery
    system_audio.py      system sound via WASAPI loopback (soundcard)
    inputs.py            keyboard shortcuts + typing activity (pynput)
  editor/
    project.py           data model (background, zooms, texts, camera layout, export) + JSON save/load
    compositor.py        renders one frame from the recordings + edits (shared by preview and export)
    media.py             random-access video reader
    exporter.py          renders the final MP4 (+ .srt)
    timemap.py           source <-> output time with cuts and speed changes
    audio.py             ffmpeg voice chain: RNNoise, breath gate, studio EQ, mixing, loudnorm
    ai.py                Whisper transcription, captions, filler/pause detection, auto zoom, typing sections
    segmentation.py      webcam background mask (mediapipe)
  models/                rnnoise_std.rnnn (BSD), selfie_segmenter.tflite (Apache 2.0)
  ui/
    main_window.py       record page <-> editor; drives the recording session
    record_page.py       source picker + recordings library
    overlays.py          camera bubble, control bar, countdown
    editor_page.py       preview, playback, undo/redo, background jobs
    panels.py            sidebar panels (background, camera, cursor, zoom, annotate, captions, smart cut, audio, export)
    timeline.py          timeline widget
packaging/               build_portable.py (Windows bundle from any OS), check_dlls.py
tests/                   engine + recorder + headless UI tests  (python -m pytest)
```

The **compositor** is the core: the live preview and the final export both call `compose_frame()`, so the export matches what you see in the editor.

## Privacy
- Keyboard recording **never stores what you type**. Only shortcut combinations (for example `Ctrl+Shift+P`) and the timestamps of key presses are saved, so typing sections can be detected. Turn it off on the record page if you prefer.
- Speech recognition, noise reduction, and background segmentation all run locally. Nothing is uploaded.

## Notes and limitations
- Cursor and click tracking uses the Win32 API on Windows and `pynput` elsewhere.
- Hiding the bubble and controls from the capture needs Windows 10 version 2004 or later.
- Window recording captures the window's area as it is when recording starts. If you move the window, the recording doesn't follow it.
- Screens taller than 1440 px are downscaled to 1440p while recording so capture keeps up in real time.
- System sound is recorded from the default output device. Some Bluetooth headsets in "hands-free" mode don't offer loopback.
- Model licences: RNNoise model (BSD-3-Clause, Xiph.Org / Jean-Marc Valin), MediaPipe selfie segmenter (Apache 2.0), Whisper models via faster-whisper (MIT).
