"""Save results to results/<rig>/<YYYY-MM-DD>/ (or straight into a clabe session folder).

Every attempt is kept: <Rig>-<Position>_<HHMMSS>.bmp / _hist.png / .json.
Each report includes the camera's expected Canopy settings (`canopy_settings`),
so it can be checked against what Canopy said at the time.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from . import __version__
from .analysis import Result
from .config import CameraTarget
from .roi import Polygon


def save_histogram_png(path: Path, img: np.ndarray, poly: Polygon, result: Result,
                       target: CameraTarget, title: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig, (ax_img, ax_h) = plt.subplots(1, 2, figsize=(12, 4.5))
    ax_img.imshow(img, cmap="gray", vmin=0, vmax=255)
    xs, ys = zip(*(list(poly) + [poly[0]]))
    ax_img.plot(xs, ys, color="red", lw=1.5)
    ax_img.set_axis_off()

    s = result.stats
    ax_h.bar(np.arange(256), s.histogram, width=1.0, color="0.3")
    lo, hi = target.histogram_mean
    ax_h.axvspan(lo, hi, color="green", alpha=0.15, label=f"target mean {lo}-{hi}")
    ax_h.axvline(s.mean, color="blue", lw=1, label=f"mean {s.mean:.1f}")
    ax_h.axvline(s.mode, color="orange", lw=1, ls="--", label=f"mode {s.mode}")
    ax_h.set_xlim(0, 255)
    ax_h.set_xlabel("intensity")
    ax_h.set_ylabel("pixels")
    ax_h.legend(loc="upper right", fontsize=8)
    ax_h.set_title(f"std {s.std:.1f} (< {target.histogram_std_max})  "
                   f"{'PASS' if result.passed else 'FAIL'}",
                   color="green" if result.passed else "red")
    fig.suptitle(title)
    fig.tight_layout()
    fig.savefig(path, dpi=100)
    plt.close(fig)


def save_result(results_dir: Path, rig: str, target: CameraTarget, img: np.ndarray,
                poly: Polygon, result: Result, *, source: str | None = None,
                camera_settings: dict[str, Any] | None = None,
                canopy_settings: dict[str, Any] | None = None,
                canopy_info: dict[str, Any] | None = None,
                assignment: dict[str, Any] | None = None,
                warnings: list[str] | None = None,
                camera_changes: dict[str, Any] | None = None,
                now: datetime | None = None, subdirs: bool = True) -> Path:
    """Write image, histogram plot and JSON report; return the JSON path.
    subdirs=False writes straight into results_dir (e.g. a clabe session folder)."""
    now = now or datetime.now()
    out = results_dir / rig / now.strftime("%Y-%m-%d") if subdirs else results_dir
    out.mkdir(parents=True, exist_ok=True)
    stem = f"{rig}-{target.position}_{now.strftime('%H%M%S')}"

    Image.fromarray(img).save(out / f"{stem}.bmp")
    save_histogram_png(out / f"{stem}_hist.png", img, poly, result, target,
                       f"{rig} {target.position} ({target.name})")

    report = {
        "app": "illum-cal",
        "app_version": __version__,
        "timestamp": now.isoformat(timespec="seconds"),
        "rig": rig,
        "camera": target.name,
        "position": target.position,
        "source": source,
        "image": f"{stem}.bmp",
        "roi_polygon": [list(p) for p in poly],
        "targets": {"histogram_mean": list(target.histogram_mean),
                    "histogram_std_max": target.histogram_std_max},
        "camera_settings": camera_settings or {},
        "canopy_settings": canopy_settings,
        "canopy": canopy_info or {},
        "camera_assignment": assignment,   # how the camera was matched to this position
        # settings illum-cal changed on the operator's request: field -> {original, value}
        "camera_changes": camera_changes or {},
        "warnings": warnings or [],
        **result.to_dict(),
    }
    path = out / f"{stem}.json"
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return path
