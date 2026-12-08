"""Histogram statistics inside the gray-card polygon, and pass/fail checks."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

import numpy as np

from .config import AnalysisLimits, CameraTarget
from .roi import Polygon, polygon_mask


@dataclass
class Check:
    name: str
    passed: bool
    value: float
    limit: str
    reason: str


@dataclass
class Stats:
    n_pixels: int
    mean: float
    std: float
    mode: int
    median: float
    mode_mean_diff: float
    saturated_fraction: float
    quadrant_means: list[float]  # TL, TR, BR, BL (uniformity hint)
    histogram: list[int] = field(repr=False)


@dataclass
class Result:
    stats: Stats
    checks: list[Check]

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    def to_dict(self) -> dict:
        return {"passed": self.passed, "stats": asdict(self.stats),
                "checks": [asdict(c) for c in self.checks]}


def compute_stats(img: np.ndarray, poly: Polygon, saturation_level: int = 254) -> Stats:
    mask = polygon_mask(img.shape, poly)
    px = img[mask]
    if px.size == 0:
        raise ValueError("polygon contains no pixels")
    hist = np.bincount(px.astype(np.uint8), minlength=256)
    mean = float(px.mean())
    mode = int(hist.argmax())

    ys, xs = np.nonzero(mask)
    cy, cx = ys.mean(), xs.mean()
    quads = []
    for sel in ((ys < cy) & (xs < cx), (ys < cy) & (xs >= cx),
                (ys >= cy) & (xs >= cx), (ys >= cy) & (xs < cx)):
        quads.append(float(img[ys[sel], xs[sel]].mean()) if sel.any() else float("nan"))

    return Stats(
        n_pixels=int(px.size),
        mean=mean,
        std=float(px.std()),
        mode=mode,
        median=float(np.median(px)),
        mode_mean_diff=abs(mode - mean),
        saturated_fraction=float((px >= saturation_level).mean()),
        quadrant_means=quads,
        histogram=hist.tolist(),
    )


def evaluate(stats: Stats, target: CameraTarget, limits: AnalysisLimits) -> list[Check]:
    lo, hi = target.histogram_mean
    checks = [
        Check("mean", lo <= stats.mean <= hi, stats.mean, f"{lo}-{hi}",
              "ok" if lo <= stats.mean <= hi else
              ("too dark: open aperture or raise IR" if stats.mean < lo
               else "too bright: close aperture or lower IR")),
        Check("std", stats.std < target.histogram_std_max, stats.std,
              f"< {target.histogram_std_max}",
              "ok" if stats.std < target.histogram_std_max
              else "illumination not uniform: check LED position / hotspots"),
        Check("mode_mean_diff", stats.mode_mean_diff < limits.mode_mean_max_diff,
              stats.mode_mean_diff, f"< {limits.mode_mean_max_diff}",
              "ok" if stats.mode_mean_diff < limits.mode_mean_max_diff
              else "histogram skewed: likely a hotspot or shadow"),
        Check("saturation", stats.saturated_fraction <= limits.saturation_max_fraction,
              stats.saturated_fraction, f"<= {limits.saturation_max_fraction}",
              "ok" if stats.saturated_fraction <= limits.saturation_max_fraction
              else "saturated pixels on the card"),
    ]
    return checks


def analyze(img: np.ndarray, poly: Polygon, target: CameraTarget,
            limits: AnalysisLimits) -> Result:
    stats = compute_stats(img, poly, limits.saturation_level)
    return Result(stats=stats, checks=evaluate(stats, target, limits))
