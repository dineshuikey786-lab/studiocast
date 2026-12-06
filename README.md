# StudioCast

A native Windows screen recorder that combines Loom-style recording (screen, webcam bubble, mic) with Screen Studio-style editing (wallpapers, smooth zooms, text, and camera layouts). It's written in Python with PySide6 (Qt).

## Features

**Recording**
- Captures any display, the webcam, and the microphone on one shared clock, so they stay in sync.
- Shows a draggable, round webcam bubble while you record. Scroll on it to resize. The bubble is hidden from the screen capture and added back in the editor, so you can still restyle or move it afterwards.
- Floating control bar with a timer, mic level meter, **pause/resume**, stop, and discard.
- 3-2-1 countdown, 30 or 60 fps.
- Records the cursor position and mouse clicks, which drive auto-zoom.

**Editor**
- **Wallpaper / background**: 8 built-in gradients and solids, custom colours, or your own image. You can also set padding, rounded corners, and a drop shadow.
- **Zoom**: add zoom segments on the timeline with smooth ease-in/out. Click or drag on the preview to choose what to zoom into. Segments can follow the cursor. **Auto-zoom on clicks** creates them for you.
- **Text**: titles and captions with fade in/out. Drag them on the preview and set size, colour, and an optional pill background.
- **Camera layout**: bubble (any corner, circle/rounded/square, adjustable size, mirror, border), side-by-side, camera only, or screen only. **Layout switches** change the layout part-way through, for example a full-camera intro followed by the bubble.
- Timeline: drag segments to move them, drag their edges to resize, double-click a row to add one, and drag the trim handles.
- Undo/redo, autosave, and playback with audio.
- **Export** to MP4 (H.264 + AAC) at 1080p, 720p, or 4K (16:9), 9:16 vertical, 1:1 square, or 4:3. Vertical exports stack the camera under the screen.

## Run it (Windows)

You need Python 3.10 or newer from python.org. Double-click **`run_windows.bat`**. The first run sets everything up, which takes a couple of minutes.

To set it up by hand:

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

To build a standalone `StudioCast.exe` that doesn't need Python, run **`build_windows.bat`**. The output goes to `dist\StudioCast\`.

Recordings are saved to `Videos\StudioCast\Recording <date>\`. Each folder holds `screen.mp4`, `camera.mp4`, `audio.wav`, `cursor.json`, and `project.json` (your edits). The originals are never modified.

## Shortcuts (editor)

| Key | Action |
|---|---|
| Space | Play / pause |
| ← / → | Step one frame |
| Delete | Delete the selected zoom, text, or layout switch |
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
  editor/
    project.py           data model (background, zooms, texts, camera layout, export) + JSON save/load
    compositor.py        renders one frame from the recordings + edits (shared by preview and export)
    media.py             random-access video reader
    exporter.py          renders the final MP4
  ui/
    main_window.py       record page <-> editor; drives the recording session
    record_page.py       source picker + recordings library
    overlays.py          camera bubble, control bar, countdown
    editor_page.py       preview, inspector panels, playback, undo/redo, export
    timeline.py          timeline widget
tests/                   engine + headless UI tests  (python -m pytest)
```

The **compositor** is the core: the live preview and the final export both call `compose_frame()`, so the export matches what you see in the editor.

## Notes and limitations
- Cursor and click tracking (used for the drawn cursor and auto-zoom) uses the Win32 API, so it only works on Windows. Elsewhere, recording works but without cursor data.
- Hiding the bubble and controls from the capture needs Windows 10 version 2004 or later. On older versions they appear in the screen recording.
- Screens taller than 1440 px are downscaled to 1440p while recording so capture keeps up in real time.
- System audio (sound from your computer, as opposed to the mic) isn't recorded yet. WASAPI loopback would be the next step.
