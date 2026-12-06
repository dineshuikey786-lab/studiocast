"""AI / analysis features.

* Speech recognition (subtitles, 99 languages) with faster-whisper (OpenAI Whisper, runs locally).
* Smart Cut: filler words ("um", "uh", "euh", "äh", "öh"…) from the transcript, and long pauses
  from the audio level.
* Typing sections and clicks -> automatic zoom / speed-up.
"""
from __future__ import annotations

import json
import re
import subprocess
import threading
from typing import Callable, Optional

import numpy as np

from ..recorder.ffmpeg import _NO_WINDOW, ffmpeg_exe
from .project import (Caption, Project, Range, SpeedSegment, Word, ZoomSegment, cursor_at, load_clicks,
                      load_cursor_track, load_keys)
from .timemap import TimeMap

WHISPER_MODELS = ["tiny", "base", "small", "medium", "large-v3"]

# Common hesitation sounds across languages (English, French, German, Spanish, Swedish, Dutch, Hindi…)
FILLERS = {
    "um", "umm", "ummm", "uh", "uhh", "uhm", "uhmm", "er", "erm", "err", "ah", "ahh", "hmm", "hm", "hmmm",
    "mm", "mmm", "mhm", "eh", "ehh", "ehm", "em", "euh", "euhm", "heu", "bah", "äh", "ähm", "öh", "öhm",
    "eeh", "este", "ehmm", "aam", "uhh-huh",
}
# Initial prompt that nudges Whisper into writing fillers instead of silently dropping them.
FILLER_PROMPT = "Umm, let me think like, hmm... Okay, here's what I'm, uh, thinking."

LANGUAGES = {
    "auto": "Auto-detect", "en": "English", "fr": "French", "de": "German", "es": "Spanish", "it": "Italian",
    "pt": "Portuguese", "nl": "Dutch", "sv": "Swedish", "no": "Norwegian", "da": "Danish", "fi": "Finnish",
    "pl": "Polish", "cs": "Czech", "ru": "Russian", "uk": "Ukrainian", "tr": "Turkish", "el": "Greek",
    "ar": "Arabic", "he": "Hebrew", "hi": "Hindi", "bn": "Bengali", "ur": "Urdu", "ta": "Tamil",
    "te": "Telugu", "mr": "Marathi", "gu": "Gujarati", "pa": "Punjabi", "kn": "Kannada", "ml": "Malayalam",
    "zh": "Chinese", "ja": "Japanese", "ko": "Korean", "vi": "Vietnamese", "th": "Thai", "id": "Indonesian",
    "ms": "Malay", "tl": "Tagalog", "fa": "Persian", "ro": "Romanian", "hu": "Hungarian", "bg": "Bulgarian",
    "hr": "Croatian", "sr": "Serbian", "sk": "Slovak", "sl": "Slovenian", "lt": "Lithuanian", "lv": "Latvian",
    "et": "Estonian", "ca": "Catalan", "sw": "Swahili", "af": "Afrikaans", "ne": "Nepali", "si": "Sinhala",
}

Progress = Optional[Callable[[float], None]]


# ---------------------------------------------------------------- audio
def decode_audio(path, sr: int = 16000) -> np.ndarray:
    """Decode any audio file to mono float32 at `sr` using ffmpeg."""
    proc = subprocess.run([ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-i", str(path), "-ac", "1",
                           "-ar", str(sr), "-f", "f32le", "-"], capture_output=True, creationflags=_NO_WINDOW)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode(errors="replace")[-800:])
    return np.frombuffer(proc.stdout, np.float32).copy()


def _activity(project: Project) -> list[float]:
    clicks = [c[0] for c in load_clicks(project)]
    _, typing = load_keys(project)
    return sorted(clicks + typing)


def detect_pauses(project: Project, min_pause: float = 0.8, margin: float = 0.15,
                  keep_activity: bool = True) -> list[Range]:
    """Silent stretches longer than `min_pause` seconds (excluding `margin` on each side).

    With keep_activity, pauses where you are clicking or typing are kept (the screen is
    showing something), since cutting them would make the demo jumpy.
    """
    if not project.has_audio:
        return []
    sr = 16000
    audio = decode_audio(project.audio_file, sr)
    hop = int(sr * 0.02)
    n = len(audio) // hop
    if n == 0:
        return []
    frames = audio[:n * hop].reshape(n, hop)
    db = 20 * np.log10(np.sqrt((frames ** 2).mean(axis=1)) + 1e-9)
    speech = np.percentile(db, 95)
    threshold = max(-55.0, speech - 30.0)
    quiet = db < threshold
    # close tiny gaps (single loud frames like clicks) inside silences
    quiet = np.convolve(quiet.astype(float), np.ones(5) / 5, mode="same") > 0.6
    activity = _activity(project) if keep_activity else []
    out: list[Range] = []
    i = 0
    while i < n:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < n and quiet[j]:
            j += 1
        s, e = i * 0.02, j * 0.02
        if e - s >= min_pause:
            cs, ce = s + margin, e - margin
            if not any(cs <= a <= ce for a in activity):
                out.append(Range(round(cs, 3), round(ce, 3), "pause"))
        i = j
    return out


# ---------------------------------------------------------------- speech recognition
def _load_whisper(model_size: str):
    from faster_whisper import WhisperModel
    device, compute = "cpu", "int8"
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() > 0:
            device, compute = "cuda", "float16"
    except Exception:
        pass
    return WhisperModel(model_size, device=device, compute_type=compute)


def transcribe(project: Project, model_size: str = "small", language: str = "auto",
               progress: Progress = None, cancel: Optional[threading.Event] = None) -> dict:
    """Run Whisper on the microphone track; caches and returns the transcript dict."""
    if not project.has_audio:
        raise RuntimeError("This recording has no microphone audio to transcribe.")
    if progress:
        progress(0.01)
    model = _load_whisper(model_size)  # downloads the model on first use
    audio = decode_audio(project.audio_file, 16000)
    duration = max(len(audio) / 16000, 0.01)
    segments, info = model.transcribe(
        audio, language=None if language == "auto" else language, word_timestamps=True,
        initial_prompt=FILLER_PROMPT, condition_on_previous_text=False, vad_filter=False)
    out = {"language": info.language, "model": model_size, "segments": []}
    for seg in segments:
        if cancel is not None and cancel.is_set():
            raise InterruptedError("cancelled")
        out["segments"].append({
            "start": round(seg.start, 3), "end": round(seg.end, 3), "text": seg.text.strip(),
            "words": [[round(float(w.start), 3), round(float(w.end), 3), w.word.strip()] for w in (seg.words or [])],
        })
        if progress:
            progress(min(0.99, seg.end / duration))
    project.transcript_file.write_text(json.dumps(out, ensure_ascii=False, indent=1))
    if progress:
        progress(1.0)
    return out


def load_transcript(project: Project) -> Optional[dict]:
    if project.transcript_file.exists():
        return json.loads(project.transcript_file.read_text(encoding="utf-8"))
    return None


def _norm(word: str) -> str:
    return re.sub(r"[^\w\-]", "", word.lower(), flags=re.UNICODE)


def detect_fillers(transcript: dict) -> list[Range]:
    """Cut ranges for filler words. Whisper's timestamps for fillers are tight, so we cut the
    gap between the neighbouring real words (bounded to ±0.6 s around the filler)."""
    words = [w for seg in transcript.get("segments", []) for w in seg.get("words", [])]
    out: list[Range] = []
    for i, (ws, we, text) in enumerate(words):
        if _norm(text) not in FILLERS:
            continue
        prev_end = words[i - 1][1] if i > 0 else max(0.0, ws - 0.6)
        next_start = words[i + 1][0] if i + 1 < len(words) else we + 0.6
        s = max(prev_end + 0.04, ws - 0.6)
        e = min(next_start - 0.04, we + 0.6)
        if e - s >= 0.08:
            out.append(Range(round(s, 3), round(e, 3), "filler"))
    return out


def make_captions(transcript: dict, max_chars: int = 42, max_dur: float = 5.0, max_gap: float = 0.9,
                  drop_fillers: bool = True) -> list[Caption]:
    caps: list[Caption] = []
    cur: list[Word] = []

    def flush():
        if cur:
            caps.append(Caption(cur[0].start, cur[-1].end, " ".join(w.text for w in cur), list(cur)))
            cur.clear()

    for seg in transcript.get("segments", []):
        words = seg.get("words") or []
        if not words:  # no word timing: one caption per segment
            flush()
            caps.append(Caption(seg["start"], seg["end"], seg["text"]))
            continue
        for ws, we, text in words:
            if drop_fillers and _norm(text) in FILLERS:
                continue
            text = text.strip()
            if not text:
                continue
            if cur and (ws - cur[-1].end > max_gap or we - cur[0].start > max_dur):
                flush()
            elif cur and len(" ".join(w.text for w in cur)) + len(text) + 1 > max_chars:
                # prefer breaking after the last comma/semicolon rather than mid-phrase
                brk = max((i for i, w in enumerate(cur[:-1]) if w.text[-1:] in ",;:，、" and i >= 1), default=None)
                if brk is not None:
                    rest = cur[brk + 1:]
                    del cur[brk + 1:]
                    flush()
                    cur.extend(rest)
                else:
                    flush()
            cur.append(Word(ws, we, text))
            if text[-1:] in ".?!。？！":
                flush()
        flush()
    return caps


def _srt_time(t: float) -> str:
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def captions_to_srt(captions: list[Caption], timemap: Optional[TimeMap] = None) -> str:
    lines = []
    n = 0
    for c in captions:
        s, e = c.start, c.end
        if timemap is not None:
            s, e = timemap.src_to_out(s), timemap.src_to_out(e)
        if e - s < 0.05:  # fully cut away
            continue
        n += 1
        lines += [str(n), f"{_srt_time(s)} --> {_srt_time(e)}", c.text, ""]
    return "\n".join(lines)


# ---------------------------------------------------------------- typing + auto zoom
def typing_sections(typing: list[float], gap: float = 1.2, min_len: float = 1.0,
                    min_keys: int = 5) -> list[tuple[float, float]]:
    out = []
    times = sorted(typing)
    i = 0
    while i < len(times):
        j = i
        while j + 1 < len(times) and times[j + 1] - times[j] <= gap:
            j += 1
        if j - i + 1 >= min_keys and times[j] - times[i] >= min_len:
            out.append((times[i], times[j]))
        i = j + 1
    return out


def auto_zoom(project: Project, scale: float = 1.8, hold: float = 1.5, use_clicks: bool = True,
              use_typing: bool = True) -> list[ZoomSegment]:
    """FocuSee/Screen Studio-style automatic zoom on clicks and typing, with smooth panning."""
    track = load_cursor_track(project)
    events: list[tuple[float, float, float, float, str]] = []  # start, end, cx, cy, reason
    clicks = load_clicks(project) if use_clicks else []
    for t, x, y in clicks:
        events.append((max(0.0, t - 0.5), t + hold, x, y, "click"))
    if use_typing:
        _, typing = load_keys(project)
        for s, e in typing_sections(typing):
            # focus where the user last clicked before typing (usually the text field)
            prior = [c for c in clicks if s - 10 <= c[0] <= s]
            if prior:
                fx, fy = prior[-1][1], prior[-1][2]
            else:
                pos = cursor_at(track, s) or (0.5, 0.5)
                fx, fy = pos
            events.append((max(0.0, s - 0.4), e + 0.8, fx, fy, "typing"))
    events.sort()
    segs: list[ZoomSegment] = []
    for s, e, x, y, reason in events:
        e = min(e, project.duration)
        if segs and s <= segs[-1].end + 1.0:   # merge so the camera doesn't bounce in and out
            last = segs[-1]
            last.end = max(last.end, e)
            if reason != last.reason:
                last.reason = "mixed"
                last.follow_cursor = True
            continue
        segs.append(ZoomSegment(start=s, end=e, scale=scale, cx=x, cy=y,
                                follow_cursor=(reason == "click" and bool(track)), reason=reason))
    return [z for z in segs if z.end - z.start >= 0.6]


def speed_up_typing(project: Project, factor: float = 3.0) -> list[SpeedSegment]:
    _, typing = load_keys(project)
    return [SpeedSegment(round(s, 3), round(e, 3), factor, "typing") for s, e in typing_sections(typing)]
