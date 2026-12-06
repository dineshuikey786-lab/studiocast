"""Record what the computer is playing (WASAPI loopback on Windows) via the `soundcard` package."""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from typing import Optional

import numpy as np

SAMPLE_RATE = 48000
BLOCK = 1024


def system_audio_available() -> tuple[bool, str]:
    try:
        import soundcard as sc
        spk = sc.default_speaker()
        sc.get_microphone(id=str(spk.name), include_loopback=True)
        return True, spk.name
    except Exception as e:
        return False, str(e)


class SystemAudioRecorder(threading.Thread):
    """Writes system.wav. WASAPI sends no data while nothing is playing, so silence is padded in
    from the recording clock to keep the track in sync with the video."""

    def __init__(self, path: Path, clock):
        super().__init__(daemon=True, name="system-audio")
        self.path, self.clock = path, clock
        self.stop_event = threading.Event()
        self.error: Optional[str] = None
        self.written = 0

    def run(self) -> None:
        try:
            if sys.platform == "win32":
                import ctypes
                ctypes.windll.ole32.CoInitializeEx(None, 0)   # WASAPI needs COM on this thread
            import soundcard as sc
            import soundfile as sf
            spk = sc.default_speaker()
            loop = sc.get_microphone(id=str(spk.name), include_loopback=True)
            with sf.SoundFile(str(self.path), "w", samplerate=SAMPLE_RATE, channels=2, subtype="PCM_16") as f, \
                    loop.recorder(samplerate=SAMPLE_RATE, channels=2, blocksize=BLOCK) as rec:
                while not self.stop_event.is_set():
                    data = rec.record(numframes=None)        # whatever is available right now
                    if not self.clock.running:
                        time.sleep(0.005)
                        continue
                    if data is not None and len(data):
                        if data.ndim == 1:
                            data = np.stack([data, data], axis=1)
                        f.write(data[:, :2])
                        self.written += len(data)
                    expected = int(self.clock.elapsed() * SAMPLE_RATE)
                    gap = expected - self.written
                    if gap > SAMPLE_RATE // 5:              # >200 ms behind: nothing was playing
                        pad = gap - SAMPLE_RATE // 20
                        f.write(np.zeros((pad, 2), np.float32))
                        self.written += pad
                    time.sleep(0.005)
        except Exception as e:
            self.error = f"{type(e).__name__}: {e}"
            if sys.platform == "win32":
                print(f"[system audio] {self.error}")
