"""Maps between source time (the recording) and output time (after trim, cuts and speed changes)."""
from __future__ import annotations

from dataclasses import dataclass

from .project import Project


@dataclass
class Piece:
    src_start: float
    src_end: float
    speed: float
    out_start: float

    @property
    def out_end(self) -> float:
        return self.out_start + (self.src_end - self.src_start) / self.speed


def _merge(ranges: list[tuple[float, float]]) -> list[tuple[float, float]]:
    out: list[list[float]] = []
    for s, e in sorted(ranges):
        if e <= s:
            continue
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return [(s, e) for s, e in out]


class TimeMap:
    MIN_PIECE = 1 / 120  # ignore slivers shorter than this

    def __init__(self, project: Project):
        start, end = project.trim_start, project.end_time
        cuts = _merge([(max(c.start, start), min(c.end, end)) for c in project.cuts])
        keep: list[tuple[float, float]] = []
        cur = start
        for s, e in cuts:
            if s > cur:
                keep.append((cur, s))
            cur = max(cur, e)
        if cur < end:
            keep.append((cur, end))

        # split kept ranges at speed boundaries
        speeds = sorted(((s.start, s.end, max(0.25, min(16.0, s.speed))) for s in project.speeds if s.end > s.start))
        self.pieces: list[Piece] = []
        out_t = 0.0
        for ks, ke in keep:
            points = {ks, ke}
            for s, e, _ in speeds:
                for p in (s, e):
                    if ks < p < ke:
                        points.add(p)
            pts = sorted(points)
            for a, b in zip(pts, pts[1:]):
                if b - a < self.MIN_PIECE:
                    continue
                mid = (a + b) / 2
                speed = next((sp for s, e, sp in speeds if s <= mid < e), 1.0)
                if self.pieces and self.pieces[-1].src_end == a and self.pieces[-1].speed == speed:
                    self.pieces[-1].src_end = b  # extend
                else:
                    self.pieces.append(Piece(a, b, speed, out_t))
                out_t = self.pieces[-1].out_end
        self.duration = out_t

    def out_to_src(self, t_out: float) -> float:
        if not self.pieces:
            return 0.0
        for p in self.pieces:
            if t_out < p.out_end:
                return p.src_start + max(0.0, t_out - p.out_start) * p.speed
        last = self.pieces[-1]
        return last.src_end

    def src_to_out(self, t_src: float) -> float:
        """Output time for a source time; cut regions map to the start of the next piece."""
        for p in self.pieces:
            if t_src < p.src_start:
                return p.out_start
            if t_src < p.src_end:
                return p.out_start + (t_src - p.src_start) / p.speed
        return self.duration

    def piece_at(self, t_src: float) -> Piece | None:
        for p in self.pieces:
            if p.src_start <= t_src < p.src_end:
                return p
        return None

    def next_kept(self, t_src: float) -> float | None:
        """If t_src is inside a cut (or before the trim start), the next playable source time."""
        if self.piece_at(t_src):
            return t_src
        for p in self.pieces:
            if p.src_start >= t_src:
                return p.src_start
        return None
