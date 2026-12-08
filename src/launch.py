"""Build the web UI app: Canopy lookup, then live cameras or offline images.

Shared by `illum-cal serve` and the clabe step (clabe_step.py).
"""

from __future__ import annotations

import glob
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from .config import Config

Log = Callable[[str], None]


class LaunchError(RuntimeError):
    """The check cannot start (no cameras, SDK missing, ...): message for the operator."""


def _stderr(msg: str) -> None:
    print(msg, file=sys.stderr)


def guess_position(path: Path) -> str | None:
    name = path.stem.lower()
    for key, pos in (("side", "Side"), ("front", "Front"), ("face", "Face"), ("frace", "Face")):
        if re.search(key, name):
            return pos
    return None


def expand_images(items: list[str]) -> list[Path]:
    out: list[Path] = []
    for item in items:
        p = Path(item)
        if p.is_dir():
            out += sorted(p.glob("*.bmp"))
        else:
            out += sorted(Path(x) for x in glob.glob(item)) or ([p] if p.exists() else [])
    return out


def canopy_lookup(cfg: Config, rig: str | None, skip: bool = False,
                  log: Log = _stderr) -> tuple[dict, dict]:
    """Expected settings per camera, and info for the UI/report."""
    from .canopy import CanopyError, get_rig_cameras

    if skip:
        return {}, {"error": "not queried (--no-canopy)"}
    if not rig:
        return {}, {"error": f"no rig id (set {cfg.canopy.get('rig_id_env_var')} or pass --rig)"}
    try:
        rc = get_rig_cameras(cfg, rig)
    except CanopyError as e:
        log(f"Canopy: {e}")
        return {}, {"error": str(e)}
    return rc.cameras, {"environment": rc.environment, "defaults_source": rc.defaults_source,
                        "problems": rc.problems}


def live_cameras(cfg: Config, expected: dict, overrides: dict[str, str]):
    """SpinnakerNetCamera per configured camera with a known serial (opened
    lazily), plus the connected cameras no position claims (unknown position,
    e.g. when Canopy is unavailable)."""
    from .spinnaker import RestoreMarker, SpinnakerNetCamera, SpinnakerSystem

    cap = cfg.capture
    system = SpinnakerSystem(cap.get("spinnaker_dll_dir"))
    marker = RestoreMarker(cfg.results_dir / ".trigger_restore.json")
    connected = set(system.serials())
    marker_kw = dict(marker=marker, trigger_policy=cap.get("trigger_policy", "auto"),
                     grab_timeout_ms=cap.get("grab_timeout_ms", 1000))
    cameras, missing = {}, []
    for name, target in cfg.cameras.items():
        serial = overrides.get(name) or overrides.get(target.position) \
            or (expected.get(name) or {}).get("serial_number")
        if not serial:
            missing.append(f"{name}: no serial (Canopy or --serial {name}=...)")
        elif str(serial) not in connected:
            missing.append(f"{name}: camera {serial} not connected")
        else:
            cameras[name] = SpinnakerNetCamera(system, str(serial), **marker_kw)
    used = {c.serial for c in cameras.values()}
    unassigned = [SpinnakerNetCamera(system, s, **marker_kw)
                  for s in sorted(connected) if s not in used]
    return system, cameras, unassigned, missing, sorted(connected)


def file_cameras(cfg: Config, images: list[str], unassigned: bool = False):
    """FileCamera per position from images named face/side/front. With
    unassigned=True every position starts unknown (to try the assign flow)."""
    from .camera import FileCamera

    files = expand_images(images)
    cameras = {}
    for name, target in cfg.cameras.items():
        mine = [f for f in files if guess_position(f) == target.position]
        if mine:
            cameras[name] = FileCamera(mine, serial=f"file:{target.position}", cycle=False)
    if not cameras:
        raise LaunchError("No images matched Face/Side/Front by file name.")
    pool: list = []
    if unassigned:
        pool, cameras = list(cameras.values()), {}
        for i, cam in enumerate(pool, 1):
            cam.serial = f"file-{i}"   # neutral: don't reveal the position
    return cameras, pool


def build_app(cfg: Config, rig: str | None, *, images: list[str] | None = None,
              unassigned: bool = False, no_canopy: bool = False,
              serials: dict[str, str] | None = None, log: Log = _stderr,
              **app_kwargs: Any):
    """Return (App, spinnaker system or None). The caller closes both:
    app.close() (restores TriggerMode), then system.close()."""
    from .server import App

    expected, canopy_info = canopy_lookup(cfg, rig, no_canopy, log)
    system = None
    if images:
        cameras, pool = file_cameras(cfg, images, unassigned)
        mode = "offline"
    else:
        from .spinnaker import SpinnakerUnavailable
        try:
            system, cameras, pool, missing, _ = live_cameras(cfg, expected, serials or {})
        except SpinnakerUnavailable as e:
            raise LaunchError(f"Spinnaker: {e}") from e
        for m in missing:
            log(f"  ! {m}")
        if not cameras and not pool:
            system.close()
            raise LaunchError("No cameras connected.")
        if pool:
            log(f"  {len(pool)} camera(s) with unknown position "
                f"({', '.join(c.serial for c in pool)}): assign them in the browser.")
        mode = "live"
    app = App(cfg, rig or "unknown-rig", cameras, expected, mode=mode,
              canopy_info=canopy_info, unassigned=pool, **app_kwargs)
    return app, system


def running_camera_programs(cfg: Config) -> list[str]:
    """Programs from config capture.camera_programs that are running (Windows).
    They hold the cameras, so the check can't open them."""
    names = [n.lower() for n in cfg.capture.get("camera_programs") or []]
    if not names or sys.platform != "win32":
        return []
    try:
        out = subprocess.run(["tasklist", "/fo", "csv", "/nh"], capture_output=True,
                             text=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    running = {line.split('","')[0].strip('"').lower() for line in out.splitlines() if line}
    return sorted(n for n in names if n in running)
