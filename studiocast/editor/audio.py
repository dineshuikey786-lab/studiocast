"""Audio pipeline (ffmpeg filters): noise reduction, voice enhancement, mixing, cuts and speed.

* AI noise reduction uses RNNoise (a small recurrent neural network, ffmpeg's `arnndn`) with the
  bundled model in studiocast/models/rnnoise_std.rnnn.
* "Studio voice" = high-pass + warmth/presence EQ + de-esser + compressor.
* Breath / mouth-noise reduction = a gentle downward gate between words.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Optional

from ..recorder.ffmpeg import _NO_WINDOW, ffmpeg_exe
from .project import AudioSettings, Project
from .timemap import TimeMap

MODELS_DIR = Path(__file__).resolve().parent.parent / "models"
RNNOISE_MODEL = "rnnoise_std.rnnn"
SAMPLE_RATE = 48000


def voice_filters(a: AudioSettings) -> list[str]:
    f: list[str] = []
    if a.noise_reduction == "standard":
        f.append("afftdn=nr=12:nf=-30:tn=1")
    elif a.noise_reduction == "ai":
        f.append(f"arnndn=m={RNNOISE_MODEL}:mix=0.9")
    elif a.noise_reduction == "ai_strong":
        f += [f"arnndn=m={RNNOISE_MODEL}", "afftdn=nr=10:nf=-35:tn=1"]
    if a.reduce_breaths:
        f.append("agate=threshold=0.012:ratio=4:attack=3:release=200:range=0.15:knee=4")
    if a.voice_enhance:
        f += ["highpass=f=80",
              "deesser=i=0.35",
              "equalizer=f=180:t=q:w=1.2:g=2",
              "equalizer=f=3200:t=q:w=1.5:g=3",
              "equalizer=f=9000:t=q:w=2:g=1.5",
              "acompressor=threshold=0.08:ratio=3:attack=8:release=180:makeup=1.6"]
    if abs(a.mic_volume - 1.0) > 1e-3:
        f.append(f"volume={a.mic_volume:.3f}")
    return f


def _atempo(speed: float) -> str:
    """atempo chain (each stage limited to 0.5..2 for best quality)."""
    parts = []
    s = speed
    while s > 2.0:
        parts.append("atempo=2.0")
        s /= 2.0
    while s < 0.5:
        parts.append("atempo=0.5")
        s /= 0.5
    if abs(s - 1.0) > 1e-4:
        parts.append(f"atempo={s:.5f}")
    return ",".join(parts)


def needs_processing(project: Project) -> bool:
    a = project.audio
    return bool(voice_filters(a)) or a.normalize or project.has_system_audio


def render_audio(project: Project, out_path: str | Path, apply_edits: bool = True,
                 timemap: Optional[TimeMap] = None) -> Optional[Path]:
    """Render the final soundtrack to a WAV. Returns None if the recording has no audio."""
    inputs: list[str] = []
    graph: list[str] = []
    labels: list[str] = []
    dur = project.duration
    if project.has_audio:
        inputs += ["-i", str(project.audio_file)]
        chain = ",".join([f"aresample={SAMPLE_RATE}", "aformat=channel_layouts=stereo", *voice_filters(project.audio),
                          f"apad=whole_dur={dur:.3f}", f"atrim=0:{dur:.3f}"])
        graph.append(f"[{len(inputs) // 2 - 1}:a]{chain}[mic]")
        labels.append("[mic]")
    if project.has_system_audio and project.audio.system_volume > 0.001:
        inputs += ["-i", str(project.system_audio_file)]
        chain = ",".join([f"aresample={SAMPLE_RATE}", "aformat=channel_layouts=stereo",
                          f"volume={project.audio.system_volume:.3f}",
                          f"apad=whole_dur={dur:.3f}", f"atrim=0:{dur:.3f}"])
        graph.append(f"[{len(inputs) // 2 - 1}:a]{chain}[sys]")
        labels.append("[sys]")
    if not labels:
        return None
    if len(labels) == 2:
        graph.append("[mic][sys]amix=inputs=2:duration=longest:normalize=0[mix]")
    else:
        graph.append(f"{labels[0]}anull[mix]")

    last = "[mix]"
    if apply_edits:
        tm = timemap or TimeMap(project)
        pieces = tm.pieces or []
        n = len(pieces)
        if n == 0:
            graph.append(f"{last}atrim=0:0.01[edit]")
        else:
            outs = "".join(f"[s{i}]" for i in range(n))
            graph.append(f"{last}asplit={n}{outs}" if n > 1 else f"{last}anull[s0]")
            for i, p in enumerate(pieces):
                chain = f"atrim={p.src_start:.4f}:{p.src_end:.4f},asetpts=PTS-STARTPTS"
                tempo = _atempo(p.speed)
                if tempo:
                    chain += "," + tempo
                graph.append(f"[s{i}]{chain}[p{i}]")
            graph.append("".join(f"[p{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[edit]")
        last = "[edit]"
    if project.audio.normalize:
        graph.append(f"{last}loudnorm=I=-16:TP=-1.5:LRA=11,aresample={SAMPLE_RATE}[out]")
    else:
        graph.append(f"{last}anull[out]")

    out_path = Path(out_path)
    cmd = [ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", *inputs,
           "-filter_complex", ";".join(graph), "-map", "[out]", "-ac", "2", "-ar", str(SAMPLE_RATE),
           "-c:a", "pcm_s16le", str(out_path)]
    # run inside the models folder so the RNNoise model path needs no escaping (Windows drive colons)
    proc = subprocess.run(cmd, capture_output=True, cwd=str(MODELS_DIR), creationflags=_NO_WINDOW)
    if proc.returncode != 0:
        raise RuntimeError("Audio processing failed:\n" + proc.stderr.decode(errors="replace")[-1500:])
    return out_path


def preview_audio_path(project: Project) -> Path:
    return project.path / "_preview_audio.wav"
