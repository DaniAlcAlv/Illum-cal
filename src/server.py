"""Local web UI: `illum-cal serve`, then open http://localhost:8765.

Runs on the rig (the cameras are local). Standard library HTTP server, one
operator at a time; the page is static/index.html (no build step).

API (JSON):
  GET  /api/state                       rig, cameras, targets, Canopy info
  POST /api/grab     {camera, polygon?, auto?}  new frame + analysis
  POST /api/analyze  {camera, polygon?, auto?}  re-analyze the last frame
  POST /api/settings {camera}           settings warnings
  POST /api/next     {camera}           next file (offline images only)
  POST /api/save     {camera, polygon}  save image, plot, JSON to results/
  POST /api/assign   {camera, position} assign a camera to Face/Side/Front
                                        (position null: unassign)
  POST /api/match    {camera}           set the non-gain settings to Canopy's
                                        (or the doc's rules without Canopy)
  POST /api/gain     {camera, value}    gain slider (0 to gain_max x factor)

Cameras whose position is unknown (e.g. Canopy unavailable) are in a pool,
keyed "SN <serial>". They can be previewed (statistics only, no pass/fail)
and assigned to a position, which gives them that position's targets.
"""

from __future__ import annotations

import base64
import io
import json
import threading
import traceback
from dataclasses import asdict, dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from . import __version__
from .analysis import analyze, compute_stats
from .camera import Camera
from .config import CameraTarget, Config
from .report import save_result
from .roi import Polygon, detect_gray_card
from .settings_check import check_settings, differences, match_targets

STATIC = Path(__file__).resolve().parent / "static"


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class CameraState:
    target: CameraTarget | None               # None: position unknown (pool)
    camera: Camera | None
    expected: dict[str, Any] | None          # Canopy (+ model defaults)
    assigned: str = "canopy"                  # canopy | manual | file | unknown
    frame: np.ndarray | None = None
    polygon: Polygon | None = None
    source: str | None = None
    saved: list[str] = field(default_factory=list)
    saved_passed: bool | None = None          # result of the last save
    last_passed: bool | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class App:
    def __init__(self, cfg: Config, rig: str, cameras: dict[str, Camera | None],
                 expected: dict[str, dict[str, Any]] | None = None, *,
                 mode: str = "offline", canopy_info: dict[str, Any] | None = None,
                 unassigned: list[Camera] | None = None,
                 results_dir: Path | None = None, results_subdirs: bool = True,
                 embedded: bool = False):
        self.cfg, self.rig, self.mode = cfg, rig, mode
        self.canopy_info = canopy_info or {}
        # Command line: results/<rig>/<date>/. clabe: straight into the session folder.
        self.results_dir = results_dir or cfg.results_dir
        self.results_subdirs = results_subdirs
        self.embedded = embedded          # run from a clabe step: "click Done in clabe"
        expected = expected or {}
        how = "file" if mode == "offline" else "canopy"
        self.cams = {name: CameraState(target=t, camera=cameras.get(name),
                                       expected=expected.get(name), assigned=how)
                     for name, t in cfg.cameras.items()}
        self.pool: dict[str, CameraState] = {}
        for cam in unassigned or []:
            self._to_pool(cam)
        self._assign_lock = threading.Lock()

    # -- helpers -----------------------------------------------------------
    def _all(self) -> dict[str, CameraState]:
        return {**self.cams, **self.pool}

    def _to_pool(self, cam: Camera) -> None:
        self.pool[f"SN {cam.serial}"] = CameraState(target=None, camera=cam, expected=None,
                                                    assigned="unknown")

    def _cam(self, body: dict) -> CameraState:
        name = body.get("camera")
        cs = self._all().get(name)
        if cs is None:
            raise ApiError(f"unknown camera {name!r}")
        return cs

    @staticmethod
    def _label(cs: CameraState) -> str:
        return cs.target.name if cs.target else f"SN {cs.camera.serial}"

    @staticmethod
    def _polygon(body: dict, shape: tuple[int, int]) -> Polygon | None:
        poly = body.get("polygon")
        if poly is None:
            return None
        try:
            pts = [(float(x), float(y)) for x, y in poly]
        except (TypeError, ValueError):
            raise ApiError("polygon must be [[x, y], ...]")
        if len(pts) < 3:
            raise ApiError("polygon needs at least 3 points")
        h, w = shape
        return [(min(max(x, 0.0), w - 1.0), min(max(y, 0.0), h - 1.0)) for x, y in pts]

    def _analyze(self, cs: CameraState, body: dict, with_image: bool) -> dict:
        if cs.frame is None:
            raise ApiError("no frame yet: grab one first")
        poly = None if body.get("auto") else self._polygon(body, cs.frame.shape)
        if poly is None and (body.get("auto") or cs.polygon is None):
            poly = detect_gray_card(cs.frame)
        cs.polygon = poly or cs.polygon
        if cs.target is None:   # unknown position: statistics only
            stats = compute_stats(cs.frame, cs.polygon, self.cfg.analysis.saturation_level)
            result_dict = {"passed": None, "stats": asdict(stats), "checks": []}
        else:
            result = analyze(cs.frame, cs.polygon, cs.target, self.cfg.analysis)
            cs.last_passed = result.passed
            result_dict = result.to_dict()
        out = {"camera": self._label(cs), "polygon": [list(p) for p in cs.polygon],
               "result": result_dict, "source": cs.source,
               "width": int(cs.frame.shape[1]), "height": int(cs.frame.shape[0])}
        if with_image:
            buf = io.BytesIO()
            Image.fromarray(cs.frame).save(buf, format="JPEG", quality=88)
            out["image"] = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
        return out

    # -- API ---------------------------------------------------------------
    def state(self) -> dict:
        cams = []
        for name, cs in self.cams.items():
            t = cs.target
            expected_serial = (cs.expected or {}).get("serial_number")
            own = cs.camera is not None and (self.mode == "live" or cs.assigned == "manual")
            serial = cs.camera.serial if own else expected_serial
            cams.append({
                "name": name, "position": t.position,
                "serial": serial, "expected_serial": expected_serial,
                "assigned": cs.assigned if cs.camera is not None else None,
                "available": cs.camera is not None,
                "targets": {"histogram_mean": list(t.histogram_mean),
                            "histogram_std_max": t.histogram_std_max},
                "hardware": {"lens": t.lens, "aperture": t.aperture,
                             "focus_range_m": list(t.focus_range_m) if t.focus_range_m else None,
                             "ir_filter": t.ir_filter},
                "saved": cs.saved, "saved_passed": cs.saved_passed,
                "last_passed": cs.last_passed,
            })
        for key, cs in self.pool.items():
            cams.append({"name": key, "position": None, "serial": cs.camera.serial,
                         "expected_serial": None, "assigned": "unknown", "available": True,
                         "targets": None, "hardware": None, "saved": [], "saved_passed": None,
                         "last_passed": None})
        return {"app_version": __version__, "rig": self.rig, "mode": self.mode,
                "embedded": self.embedded, "canopy": self.canopy_info,
                "limits": {"mode_mean_max_diff": self.cfg.analysis.mode_mean_max_diff,
                           "saturation_max_fraction": self.cfg.analysis.saturation_max_fraction,
                           "saturation_level": self.cfg.analysis.saturation_level},
                "cameras": cams}

    def _release_others(self, cs: CameraState) -> None:
        """Close the other live cameras, so a changed TriggerMode is restored as
        soon as the operator moves on."""
        for other in self._all().values():
            if other is not cs and getattr(other.camera, "is_open", False):
                with other.lock:
                    other.camera.close()

    def grab(self, body: dict) -> dict:
        cs = self._cam(body)
        if cs.camera is None:
            raise ApiError(f"no camera available for {self._label(cs)}", 409)
        self._release_others(cs)
        with cs.lock:
            try:
                cs.frame = cs.camera.grab()
            except Exception as e:
                if type(e).__name__ in ("CameraError", "SpinnakerUnavailable"):
                    raise ApiError(str(e), 409)
                raise
            cs.source = str(getattr(cs.camera, "current", "")) or f"camera {cs.camera.serial}"
            return self._analyze(cs, body, with_image=True)

    def analyze(self, body: dict) -> dict:
        cs = self._cam(body)
        with cs.lock:
            return self._analyze(cs, body, with_image=bool(body.get("image")))

    def settings(self, body: dict) -> dict:
        cs = self._cam(body)
        if cs.camera is not None:
            self._release_others(cs)
        with cs.lock:
            live = cs.camera.read_settings() if cs.camera is not None else None
        warnings = [x.to_dict() for x in check_settings(cs.expected, live, self.cfg.camera_rules)]
        exp_serial = (cs.expected or {}).get("serial_number")
        if cs.assigned == "manual" and exp_serial and str(exp_serial) != str(cs.camera.serial):
            warnings.insert(0, {"source": "assignment", "field": "serial_number",
                                "message": f"Canopy lists camera {exp_serial} for this position, "
                                           f"but camera {cs.camera.serial} was assigned by hand."})
        if cs.target is None:
            warnings.insert(0, {"source": "info", "field": "position",
                                "message": "Position unknown: assign this camera to Face, Side "
                                           "or Front to check it against its targets."})
        out = {"camera": self._label(cs), "expected": cs.expected, "live": live,
               "warnings": warnings}
        if live is not None and hasattr(cs.camera, "apply_settings"):
            targets, source = match_targets(cs.expected, self.cfg.camera_rules)
            out["match"] = {"source": source, "differences": differences(targets, live)}
            out["gain"] = self._gain_info(cs, live)
            out["changes"] = getattr(cs.camera, "changes", {})
        return out

    def _gain_range(self) -> tuple[float, float]:
        rules = self.cfg.camera_rules
        rec = float(rules.get("gain_max", 5))
        return rec, rec * float(rules.get("gain_slider_max_factor", 3))

    def _gain_info(self, cs: CameraState, live: dict) -> dict:
        rec, top = self._gain_range()
        canopy = (cs.expected or {}).get("gain")
        return {"value": live.get("gain"), "auto": live.get("gain_auto"),
                "canopy": None if canopy is None else float(canopy),
                "recommended_max": rec, "max": top}

    def _live_camera(self, body: dict) -> CameraState:
        cs = self._cam(body)
        if cs.camera is None or not hasattr(cs.camera, "apply_settings"):
            raise ApiError("settings can only be changed on a live camera", 409)
        self._release_others(cs)
        return cs

    def match(self, body: dict) -> dict:
        """Set the non-gain settings to Canopy's (doc rules without Canopy)."""
        cs = self._live_camera(body)
        with cs.lock:
            targets, source = match_targets(cs.expected, self.cfg.camera_rules)
            result = cs.camera.apply_settings(targets)
        return {**self.settings(body), "applied": {"source": source, **result}}

    def gain(self, body: dict) -> dict:
        cs = self._live_camera(body)
        try:
            value = float(body.get("value"))
        except (TypeError, ValueError):
            raise ApiError("value must be a number")
        _, top = self._gain_range()
        if not 0 <= value <= top:
            raise ApiError(f"gain must be between 0 and {top}")
        with cs.lock:
            try:
                actual = cs.camera.set_gain(value)
            except Exception as e:
                if type(e).__name__ == "CameraError":
                    raise ApiError(str(e), 409)
                raise
        return {"camera": self._label(cs), "gain": actual}

    def assign(self, body: dict) -> dict:
        """Move a camera to a position (or back to the pool with position null).
        A camera already in that position goes back to the pool."""
        key, position = body.get("camera"), body.get("position")
        with self._assign_lock:
            src = self._cam(body)
            cam = src.camera
            if cam is None:
                raise ApiError(f"{key} has no camera to assign", 409)
            if position is None:
                if src.target is None:
                    return self.state()
                self._to_pool(cam)
                self._reset(src, camera=None)
                return self.state()
            dst = self.cams.get(position)
            if dst is None:
                raise ApiError(f"unknown position {position!r}")
            if dst is src:
                return self.state()
            if dst.camera is not None:
                self._to_pool(dst.camera)
            self._reset(dst, camera=cam, assigned="manual")
            if src.target is None:
                self.pool.pop(key, None)
            else:
                self._reset(src, camera=None)
        return self.state()

    @staticmethod
    def _reset(cs: CameraState, camera: Camera | None, assigned: str | None = None) -> None:
        with cs.lock:
            cs.camera = camera
            cs.frame = cs.polygon = cs.source = None
            cs.last_passed = cs.saved_passed = None   # a save of the old camera doesn't count
            if assigned:
                cs.assigned = assigned

    def next_file(self, body: dict) -> dict:
        cs = self._cam(body)
        if not hasattr(cs.camera, "next"):
            raise ApiError("next is only for offline images", 409)
        with cs.lock:
            cs.camera.next()
            cs.polygon = None  # new image: detect the card again
        return self.grab(body)

    def save(self, body: dict) -> dict:
        cs = self._cam(body)
        if cs.target is None:
            raise ApiError("assign this camera to Face, Side or Front before saving", 409)
        with cs.lock:
            if cs.frame is None:
                raise ApiError("no frame to save")
            poly = self._polygon(body, cs.frame.shape) or cs.polygon
            result = analyze(cs.frame, poly, cs.target, self.cfg.analysis)
            live = cs.camera.read_settings() if cs.camera is not None else None
            warnings = [x.message for x in check_settings(cs.expected, live, self.cfg.camera_rules)
                        if x.source != "info"]
            canopy_gain = (cs.expected or {}).get("gain")
            if live and canopy_gain is not None and live.get("gain") is not None                     and abs(float(live["gain"]) - float(canopy_gain)) > 0.05:
                warnings.insert(0, f"Gain {live['gain']:.2f} was used; Canopy has {canopy_gain}: "
                                   f"update Canopy {cs.target.name}.gain if this gain is kept.")
            path = save_result(self.results_dir, self.rig, cs.target, cs.frame, poly, result,
                               subdirs=self.results_subdirs,
                               source=cs.source, camera_settings=live or {},
                               canopy_settings=cs.expected,
                               canopy_info={k: v for k, v in self.canopy_info.items()
                                            if k in ('environment', 'defaults_source', 'error')},
                               assignment={"how": cs.assigned,
                                           "serial": getattr(cs.camera, "serial", None)},
                               camera_changes=getattr(cs.camera, "changes", None) or None,
                               warnings=warnings)
            cs.saved.append(str(path))
            cs.saved_passed = cs.last_passed = result.passed
        return {"camera": cs.target.name, "path": str(path), "passed": result.passed}

    def summary(self) -> dict:
        """Per position: the last saved result. A position passes only if its
        last save passed."""
        positions = {}
        for name, cs in self.cams.items():
            positions[cs.target.position] = {
                "camera": name,
                "serial": getattr(cs.camera, "serial", None),
                "assigned": cs.assigned if cs.camera is not None else None,
                "saved": len(cs.saved),
                "passed": cs.saved_passed,
                "report": cs.saved[-1] if cs.saved else None,
            }
        failing = [p for p, s in positions.items() if s["passed"] is not True]
        return {"rig": self.rig, "mode": self.mode, "passed": not failing,
                "failing": failing, "positions": positions,
                "unassigned": [cs.camera.serial for cs in self.pool.values()],
                "canopy": {k: v for k, v in self.canopy_info.items()
                           if k in ("environment", "defaults_source", "error")}}

    def close(self) -> None:
        for cs in self._all().values():
            if cs.camera is not None:
                cs.camera.close()


ROUTES = {"/api/grab": App.grab, "/api/analyze": App.analyze, "/api/settings": App.settings,
          "/api/next": App.next_file, "/api/save": App.save, "/api/assign": App.assign,
          "/api/match": App.match, "/api/gain": App.gain}


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"illum-cal/{__version__}"

        def log_message(self, fmt, *args):  # keep the console quiet
            pass

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, obj: Any) -> None:
            self._send(status, json.dumps(obj).encode(), "application/json")

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            elif self.path == "/api/state":
                self._json(200, app.state())
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            fn = ROUTES.get(self.path)
            if fn is None:
                return self._json(404, {"error": "not found"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                self._json(200, fn(app, body))
            except ApiError as e:
                self._json(e.status, {"error": str(e)})
            except Exception as e:  # report, keep serving
                traceback.print_exc()
                self._json(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def page_url(host: str, port: int) -> str:
    """The address to open: localhost for a local bind, the computer's name
    when listening on the network (so another computer can open it)."""
    if host in ("127.0.0.1", "localhost", "::1"):
        return f"http://127.0.0.1:{port}"
    if host in ("0.0.0.0", "::", ""):
        import socket
        host = socket.gethostname()
    return f"http://{host}:{port}"


class BackgroundServer:
    """The web UI on a background thread (used by the clabe step). stop()
    shuts the server down; closing the cameras is up to the caller."""

    def __init__(self, app: App, host: str = "127.0.0.1", port: int = 0):
        self.httpd = ThreadingHTTPServer((host, port), make_handler(app))
        self.httpd.daemon_threads = True
        self.url = page_url(host, self.httpd.server_address[1])
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="illum-cal-http",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self._thread.join(timeout=5)


def serve(app: App, host: str = "127.0.0.1", port: int = 8765,
          open_browser: bool = True) -> None:
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    url = page_url(host, httpd.server_address[1])
    print(f"illum-cal {__version__}: {app.rig} ({app.mode}) at {url}  (Ctrl+C to stop)")
    if open_browser:
        import webbrowser
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        app.close()
