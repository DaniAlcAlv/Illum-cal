"""Live cameras through the Spinnaker .NET API (SDK 1.29.0.5) and pythonnet.

HARD RULES
- Camera settings are never changed. The only node this module writes is
  `TriggerMode`, and only when a hardware-triggered camera gives no frames
  (no triggers while Bonsai is closed). It is always restored: in close(), at
  exit, and, if the process was killed, the next time the camera is opened
  (from a restore marker file).
- The installed SDK is used as is (SpinnakerNET_v140.dll); nothing is
  installed or upgraded.

Only one process can open a camera: Bonsai and SpinView must be closed.
"""

from __future__ import annotations

import atexit
import ctypes
import json
import os
import sys
import threading
import weakref
from pathlib import Path
from typing import Any

import numpy as np

DEFAULT_DLL_DIR = r"C:\Program Files\Point Grey Research\Spinnaker\bin64\vs2015"
EXPECTED_SDK_VERSION = "1.29.0.5"
SPINNAKER_ERR_TIMEOUT = -1011
WRITABLE_NODES = frozenset({"TriggerMode"})   # the only node we may ever write


class SpinnakerUnavailable(RuntimeError):
    pass


class CameraError(RuntimeError):
    pass


# -- SDK loading ---------------------------------------------------------------

_sdk: dict[str, Any] = {}
_sdk_lock = threading.Lock()


def load_sdk(dll_dir: str | None = None) -> dict[str, Any]:
    """Load SpinnakerNET_v140.dll once; return the .NET types we use."""
    with _sdk_lock:
        if _sdk:
            return _sdk
        dll_dir = dll_dir or DEFAULT_DLL_DIR
        if not Path(dll_dir, "SpinnakerNET_v140.dll").exists():
            raise SpinnakerUnavailable(f"SpinnakerNET_v140.dll not found in {dll_dir}")
        try:
            os.add_dll_directory(dll_dir)
            os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")
            sys.path.append(dll_dir)
            from pythonnet import load
            try:
                load("netfx")
            except RuntimeError:
                pass  # runtime already loaded
            import clr  # type: ignore
            asm = clr.AddReference("SpinnakerNET_v140")
            from SpinnakerNET import ManagedSystem  # type: ignore
            from SpinnakerNET.GenApi import IBool, IEnum, IFloat, IInteger, IString  # type: ignore
        except Exception as e:  # pythonnet missing, wrong runtime, ...
            raise SpinnakerUnavailable(f"cannot load Spinnaker .NET API: {e}") from e
        version = str(asm.GetName().Version)
        _sdk.update(ManagedSystem=ManagedSystem, IBool=IBool, IEnum=IEnum, IFloat=IFloat,
                    IInteger=IInteger, IString=IString, version=version)
        if version != EXPECTED_SDK_VERSION:
            print(f"warning: SpinnakerNET {version}, expected {EXPECTED_SDK_VERSION}",
                  file=sys.stderr)
        return _sdk


class SpinnakerSystem:
    """Owns the single ManagedSystem and the camera list."""

    def __init__(self, dll_dir: str | None = None):
        self.sdk = load_sdk(dll_dir)
        self.system = self.sdk["ManagedSystem"]()
        self._list = None
        self._cameras: "weakref.WeakSet[SpinnakerNetCamera]" = weakref.WeakSet()
        atexit.register(self.close)

    def camera_list(self):
        if self._list is None:
            self._list = self.system.GetCameras()
        return self._list

    def serials(self) -> list[str]:
        """Serials of connected cameras (transport layer only; nothing is opened)."""
        out = []
        cl = self.camera_list()
        # No Dispose here: the list hands out the same camera objects that
        # get() returns later; they are released when the list is cleared (close).
        for i in range(cl.Count):
            cam = cl.GetByIndex(i)
            node = cam.GetTLDeviceNodeMap().GetNode[self.sdk["IString"]]("DeviceSerialNumber")
            out.append(str(node.Value) if node is not None else "?")
        return out

    def get(self, serial: str):
        cam = self.camera_list().GetBySerial(str(serial))
        if cam is None:
            raise CameraError(f"camera {serial} not connected (connected: {self.serials()})")
        return cam

    def close(self) -> None:
        for c in list(self._cameras):
            c.close()
        if self._list is not None:
            self._list.Clear()
            self._list = None
        if self.system is not None:
            self.system.Dispose()
            self.system = None


# -- restore marker --------------------------------------------------------------

class RestoreMarker:
    """Records original TriggerMode values while they are changed, so a killed
    process can still restore them the next time the camera is opened."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> dict[str, str]:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def get(self, serial: str) -> str | None:
        with self._lock:
            return self._read().get(str(serial))

    def set(self, serial: str, original: str) -> None:
        with self._lock:
            d = self._read()
            d[str(serial)] = original
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(d, indent=2), encoding="utf-8")

    def clear(self, serial: str) -> None:
        with self._lock:
            d = self._read()
            if d.pop(str(serial), None) is not None:
                if d:
                    self.path.write_text(json.dumps(d, indent=2), encoding="utf-8")
                else:
                    self.path.unlink(missing_ok=True)


# -- camera ------------------------------------------------------------------------

# Canopy field name -> (Spinnaker node, kind)
SETTINGS_NODES: dict[str, tuple[str, str]] = {
    "exposure": ("ExposureTime", "IFloat"),
    "exposure_auto": ("ExposureAuto", "IEnum"),
    "gain": ("Gain", "IFloat"),
    "gain_auto": ("GainAuto", "IEnum"),
    "gamma": ("Gamma", "IFloat"),
    "gamma_enabled": ("GammaEnable", "IBool"),
    "binning": ("BinningHorizontal", "IInteger"),
    "binning_vertical": ("BinningVertical", "IInteger"),
    "pixel_format": ("PixelFormat", "IEnum"),
    "adc_bit_depth": ("AdcBitDepth", "IEnum"),
    "trigger_mode": ("TriggerMode", "IEnum"),
    "trigger_source": ("TriggerSource", "IEnum"),
    "acquisition_mode": ("AcquisitionMode", "IEnum"),
    "model": ("DeviceModelName", "IString"),
    "firmware": ("DeviceFirmwareVersion", "IString"),
}
ROI_NODES = {"x": "OffsetX", "y": "OffsetY", "width": "Width", "height": "Height"}


def _is_timeout(e: Exception) -> bool:
    code = getattr(e, "ErrorCode", None)
    try:
        if code is not None and int(code) == SPINNAKER_ERR_TIMEOUT:
            return True
    except (TypeError, ValueError):
        pass
    return "timeout" in str(e).lower() or "-1011" in str(e)


class SpinnakerNetCamera:
    """A camera opened by serial. Opens lazily, can be closed and reopened.

    trigger_policy:
      "auto"  - if TriggerMode is On and no frame arrives, set it Off (restored on close)
      "never" - never touch TriggerMode; a triggered camera without triggers times out
    """

    def __init__(self, system: SpinnakerSystem, serial: str, *, marker: RestoreMarker,
                 trigger_policy: str = "auto", grab_timeout_ms: int = 1000):
        if trigger_policy not in ("auto", "never"):
            raise ValueError("trigger_policy must be 'auto' or 'never'")
        self.system, self.serial = system, str(serial)
        self.marker, self.trigger_policy = marker, trigger_policy
        self.grab_timeout_ms = int(grab_timeout_ms)
        self._cam = None
        self._nodemap = None
        self._original_trigger: str | None = None
        self._lock = threading.RLock()
        system._cameras.add(self)

    # -- nodes ---------------------------------------------------------------
    def _node(self, name: str, kind: str):
        try:
            node = self._nodemap.GetNode[self.system.sdk[kind]](name)
        except Exception:  # InvalidCastException: node has another type on this model
            return None
        if node is None or not node.IsAvailable or not node.IsReadable:
            return None
        return node

    def _read(self, name: str, kind: str) -> Any:
        node = self._node(name, kind)
        if node is None:
            return None
        v = node.Value
        if kind == "IEnum":
            return str(v.String)
        if kind == "IFloat":
            return float(v)
        if kind == "IInteger":
            return int(v)
        if kind == "IBool":
            return bool(v)
        return str(v)

    def _write_enum(self, name: str, value: str) -> None:
        if name not in WRITABLE_NODES:  # hard rule: never change other settings
            raise PermissionError(f"illum-cal never writes camera node {name!r}")
        node = self._nodemap.GetNode[self.system.sdk["IEnum"]](name)
        if node is None or not node.IsWritable:
            raise CameraError(f"{name} is not writable on camera {self.serial}")
        node.FromString(value)

    # -- lifecycle -----------------------------------------------------------
    @property
    def is_open(self) -> bool:
        return self._cam is not None

    def open(self) -> None:
        with self._lock:
            if self._cam is not None:
                return
            cam = self.system.get(self.serial)
            try:
                cam.Init()
            except Exception as e:
                raise CameraError(f"cannot open camera {self.serial}: {e}. "
                                  "Close Bonsai and SpinView and try again.") from e
            self._cam, self._nodemap = cam, cam.GetNodeMap()
            # A previous run was killed while TriggerMode was changed: restore it now.
            pending = self.marker.get(self.serial)
            if pending is not None:
                if self._read("TriggerMode", "IEnum") != pending:
                    self._stop()
                    self._write_enum("TriggerMode", pending)
                self.marker.clear(self.serial)

    def close(self) -> None:
        with self._lock:
            if self._cam is None:
                return
            try:
                self._stop()
                self._restore_trigger()
            finally:
                # DeInit only: the camera object belongs to the system's camera
                # list (disposing it breaks reopening); released on system close.
                try:
                    self._cam.DeInit()
                finally:
                    self._cam = self._nodemap = None

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def _stop(self) -> None:
        if self._cam is not None and self._cam.IsStreaming():
            self._cam.EndAcquisition()

    def _restore_trigger(self) -> None:
        if self._original_trigger is None:
            return
        self._stop()
        self._write_enum("TriggerMode", self._original_trigger)
        self.marker.clear(self.serial)
        self._original_trigger = None

    def _trigger_off(self) -> None:
        original = self._read("TriggerMode", "IEnum")
        self.marker.set(self.serial, original)   # before changing anything
        self._stop()
        self._write_enum("TriggerMode", "Off")
        self._original_trigger = original

    @property
    def trigger_changed(self) -> bool:
        return self._original_trigger is not None

    # -- Camera protocol -----------------------------------------------------
    def read_settings(self) -> dict[str, Any]:
        with self._lock:
            self.open()
            s: dict[str, Any] = {"serial_number": self.serial}
            for key, (name, kind) in SETTINGS_NODES.items():
                s[key] = self._read(name, kind)
            s["region_of_interest"] = {k: self._read(n, "IInteger") for k, n in ROI_NODES.items()}
            if self._original_trigger is not None:
                # Report the camera's own trigger mode, not our temporary change.
                s["trigger_mode"] = self._original_trigger
                s["trigger_mode_during_capture"] = "Off"
            return s

    def grab(self) -> np.ndarray:
        """One fresh Mono8 frame (acquisition is started and stopped per grab,
        so the preview never shows old buffered frames)."""
        with self._lock:
            self.open()
            fmt = self._read("PixelFormat", "IEnum")
            if fmt != "Mono8":
                raise CameraError(f"camera {self.serial} pixel format is {fmt}; only Mono8 "
                                  "is supported (settings are not changed)")
            try:
                return self._grab_once()
            except Exception as e:
                if not _is_timeout(e):
                    raise
                trig = self._read("TriggerMode", "IEnum")
                if trig != "On" or self.trigger_policy != "auto" or self.trigger_changed:
                    raise CameraError(f"no frame from camera {self.serial} within "
                                      f"{self.grab_timeout_ms} ms (TriggerMode {trig})") from e
            self._trigger_off()
            return self._grab_once()

    def _grab_once(self) -> np.ndarray:
        self._cam.BeginAcquisition()
        try:
            for _ in range(3):
                img = self._cam.GetNextImage(self.grab_timeout_ms)
                try:
                    if img.IsIncomplete:
                        continue
                    h, w, stride = int(img.Height), int(img.Width), int(img.Stride) or int(img.Width)
                    ptr = int(img.DataPtr.ToInt64())
                    buf = ctypes.string_at(ptr, h * stride)
                    return np.frombuffer(buf, np.uint8).reshape(h, stride)[:, :w].copy()
                finally:
                    img.Release()
            raise CameraError(f"camera {self.serial}: incomplete images")
        finally:
            self._stop()
