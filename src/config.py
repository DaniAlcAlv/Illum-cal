"""Load config/illum_cal.yaml."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = REPO_ROOT / "config" / "illum_cal.yaml"


@dataclass(frozen=True)
class CameraTarget:
    name: str
    position: str
    histogram_mean: tuple[float, float]
    histogram_std_max: float
    ir_filter: bool | None = None
    lens: str | None = None
    aperture: str | None = None
    focus_range_m: tuple[float, float] | None = None


@dataclass(frozen=True)
class AnalysisLimits:
    mode_mean_max_diff: float = 20
    saturation_max_fraction: float = 0.01
    saturation_level: int = 254


@dataclass(frozen=True)
class Config:
    canopy: dict[str, Any]
    camera_rules: dict[str, Any]
    capture: dict[str, Any]
    cameras: dict[str, CameraTarget]
    analysis: AnalysisLimits
    results_dir: Path
    source: Path = field(default=DEFAULT_CONFIG)
    clabe: dict[str, Any] = field(default_factory=dict)

    def rig_id(self) -> str | None:
        """Rig id from the env var named in the config (e.g. FRG.14-A)."""
        return os.environ.get(self.canopy.get("rig_id_env_var", "aibs_rig_id")) or None

    def camera_by_position(self, position: str) -> CameraTarget:
        """Look up a target by position (Face/Side/Front) or by camera name."""
        key = position.strip().lower()
        for cam in self.cameras.values():
            if key in (cam.name.lower(), cam.position.lower()):
                return cam
        raise KeyError(f"No camera target for {position!r}; known: {list(self.cameras)}")


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path) if path else DEFAULT_CONFIG
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))

    cameras = {}
    for name, c in (raw.get("cameras") or {}).items():
        cameras[name] = CameraTarget(
            name=name,
            position=c["position"],
            histogram_mean=tuple(c["histogram_mean"]),
            histogram_std_max=float(c["histogram_std_max"]),
            ir_filter=c.get("ir_filter"),
            lens=c.get("lens"),
            aperture=c.get("aperture"),
            focus_range_m=tuple(c["focus_range_m"]) if c.get("focus_range_m") else None,
        )

    results_dir = Path((raw.get("output") or {}).get("results_dir", "results"))
    if not results_dir.is_absolute():
        results_dir = REPO_ROOT / results_dir

    return Config(
        canopy=raw.get("canopy") or {},
        camera_rules=raw.get("camera_rules") or {},
        capture=raw.get("capture") or {},
        cameras=cameras,
        analysis=AnalysisLimits(**(raw.get("analysis") or {})),
        results_dir=results_dir,
        source=path,
        clabe=raw.get("clabe") or {},
    )
