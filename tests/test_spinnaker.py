"""SpinnakerNetCamera logic against a fake Spinnaker SDK (no hardware, no DLL).

The key property: the only node ever written is TriggerMode, and it is always
restored.
"""

import ctypes
import weakref

import numpy as np
import pytest

from illum_cal.settings_check import check_settings
from illum_cal.spinnaker import (CameraError, RestoreMarker, SpinnakerNetCamera,
                                 SETTINGS_NODES, ROI_NODES)


class FakeTimeout(Exception):
    ErrorCode = -1011


class EnumValue:
    def __init__(self, s):
        self.String = s


class Node:
    def __init__(self, cam, name, value, writable=True):
        self.cam, self.name, self._v = cam, name, value
        self.IsAvailable = self.IsReadable = True
        self.IsWritable = writable

    @property
    def Value(self):
        return EnumValue(self._v) if isinstance(self._v, str) and self.name in ENUMS else self._v

    def FromString(self, s):
        if self.cam.streaming:
            raise RuntimeError("cannot write while streaming")
        self.cam.writes.append((self.name, s))
        self._v = s


ENUMS = {"ExposureAuto", "GainAuto", "PixelFormat", "AdcBitDepth", "TriggerMode",
         "TriggerSource", "AcquisitionMode"}


class NodeMap:
    def __init__(self, nodes):
        self.nodes = nodes

    class _Getter:
        def __init__(self, nm):
            self.nm = nm

        def __getitem__(self, kind):
            return lambda name: self.nm.nodes.get(name)

    @property
    def GetNode(self):
        return NodeMap._Getter(self)


class Image:
    def __init__(self, h, w, value):
        self.Height, self.Width, self.Stride = h, w, w
        self._buf = ctypes.create_string_buffer(bytes([value]) * (h * w))
        self.IsIncomplete = False
        self.released = False
        addr = ctypes.addressof(self._buf)
        self.DataPtr = type("Ptr", (), {"ToInt64": lambda _self: addr})()

    def Release(self):
        self.released = True


class FakeCam:
    def __init__(self, trigger="On", pixel_format="Mono8", init_error=None):
        self.writes, self.streaming, self.inited, self.disposed = [], False, False, False
        self.init_error = init_error
        values = {"ExposureTime": 1000.0, "ExposureAuto": "Off", "Gain": 3.0, "GainAuto": "Off",
                  "Gamma": 1.0, "GammaEnable": False, "BinningHorizontal": 1,
                  "BinningVertical": 1, "PixelFormat": pixel_format, "AdcBitDepth": "Bit8",
                  "TriggerMode": trigger, "TriggerSource": "Line0",
                  "AcquisitionMode": "Continuous", "DeviceModelName": "BFS-U3-16S2M",
                  "DeviceFirmwareVersion": "1.0", "OffsetX": 0, "OffsetY": 0,
                  "Width": 720, "Height": 540}
        self.nm = NodeMap({k: Node(self, k, v) for k, v in values.items()})

    def Init(self):
        if self.disposed:   # like SpinnakerNET: a disposed camera can't be used
            raise RuntimeError("Cannot access a disposed object.")
        if self.init_error:
            raise RuntimeError(self.init_error)
        self.inited = True

    def DeInit(self):
        self.inited = False

    def Dispose(self):
        self.disposed = True

    def GetNodeMap(self):
        return self.nm

    def BeginAcquisition(self):
        self.streaming = True

    def EndAcquisition(self):
        self.streaming = False

    def IsStreaming(self):
        return self.streaming

    def GetNextImage(self, timeout):
        if self.nm.nodes["TriggerMode"]._v == "On":
            raise FakeTimeout("Spinnaker: Failed waiting for EventData on NEW_BUFFER_DATA event. [-1011]")
        return Image(540, 720, 120)


class FakeSystem:
    def __init__(self, cam):
        self.cam = cam
        self.sdk = {k: k for k in ("IBool", "IEnum", "IFloat", "IInteger", "IString")}
        self._cameras = weakref.WeakSet()

    def get(self, serial):
        return self.cam


@pytest.fixture
def marker(tmp_path):
    return RestoreMarker(tmp_path / ".trigger_restore.json")


def make(cam, marker, **kw):
    return SpinnakerNetCamera(FakeSystem(cam), "123", marker=marker, **kw)


def test_free_running_camera_is_never_written(marker):
    cam = FakeCam(trigger="Off")
    c = make(cam, marker)
    img = c.grab()
    assert img.shape == (540, 720) and img.dtype == np.uint8 and img.mean() == 120
    c.read_settings()
    c.close()
    assert cam.writes == [] and not cam.streaming and not cam.inited
    # the camera object belongs to the SDK's camera list: never disposed by us
    assert not cam.disposed


def test_camera_can_be_reopened_after_close(marker):
    cam = FakeCam(trigger="Off")
    c = make(cam, marker)
    c.grab()
    c.close()
    c.grab()          # e.g. the operator selects this camera again in the UI
    c.close()
    assert not cam.disposed and not cam.inited


def test_triggered_camera_trigger_off_then_restored(marker):
    cam = FakeCam(trigger="On")
    c = make(cam, marker)
    assert c.grab().mean() == 120
    assert cam.writes == [("TriggerMode", "Off")]
    assert marker.get("123") == "On"           # recorded before the change
    s = c.read_settings()
    assert s["trigger_mode"] == "On" and s["trigger_mode_during_capture"] == "Off"
    c.grab()                                    # no second change
    assert cam.writes == [("TriggerMode", "Off")]
    c.close()
    assert cam.writes == [("TriggerMode", "Off"), ("TriggerMode", "On")]
    assert marker.get("123") is None and not marker.path.exists()


def test_trigger_policy_never(marker):
    cam = FakeCam(trigger="On")
    c = make(cam, marker, trigger_policy="never")
    with pytest.raises(CameraError, match="TriggerMode On"):
        c.grab()
    c.close()
    assert cam.writes == []


def test_restore_after_killed_process(marker):
    cam = FakeCam(trigger="Off")               # left Off by a killed run
    marker.set("123", "On")
    c = make(cam, marker, trigger_policy="never")
    c.open()
    assert cam.writes == [("TriggerMode", "On")]
    assert marker.get("123") is None
    c.close()


def test_only_trigger_mode_can_be_written(marker):
    c = make(FakeCam(), marker)
    c.open()
    for node in [n for n, _ in SETTINGS_NODES.values()] + list(ROI_NODES.values()):
        if node != "TriggerMode":
            with pytest.raises(PermissionError):
                c._write_enum(node, "x")
    c.close()


def test_non_mono8_is_refused_not_changed(marker):
    cam = FakeCam(trigger="Off", pixel_format="Mono16")
    c = make(cam, marker)
    with pytest.raises(CameraError, match="Mono8"):
        c.grab()
    c.close()
    assert cam.writes == []


def test_camera_in_use(marker):
    c = make(FakeCam(init_error="in use"), marker)
    with pytest.raises(CameraError, match="Close Bonsai"):
        c.open()


def test_live_settings_match_canopy(marker):
    c = make(FakeCam(trigger="Off"), marker)
    live = c.read_settings()
    c.close()
    expected = {"exposure": 1000, "gain": 3.0, "gamma": None, "binning": 1,
                "pixel_format": 0, "adc_bit_depth": 0,
                "region_of_interest": {"x": 0, "y": 0, "width": 720, "height": 540}}
    rules = {"exposure_auto": "Off", "exposure_time_us": 1000, "gain_auto": "Off",
             "gain_max": 5, "gamma": 1}
    assert check_settings(expected, live, rules) == []
    bad = {**expected, "pixel_format": 1, "region_of_interest": {"x": 8, "y": 0, "width": 0, "height": 0}}
    fields = {w.field for w in check_settings(bad, live, rules)}
    assert fields == {"pixel_format", "region_of_interest.x"}
