"""Canopy client tests with a fake transport (synthetic data, no network).

The values below are made up: real Canopy data must never be written to disk.
"""

import json

import pytest

from illum_cal.canopy import CanopyClient, CanopyError, WriteRefused, get_rig_cameras
from illum_cal.config import load_config

TOOLS = [{"name": n, "annotations": {"readOnlyHint": True}}
         for n in ("list_namespaces", "get_config", "explain_field", "compare_rigs",
                   "find_field", "read_file")]
TOOLS.append({"name": "set_value", "annotations": {"destructiveHint": False}})

FAKE_CAMERAS = {
    "FaceCamera": {"serial_number": "11111111", "gain": 3.0},
    "SideCamera": {"serial_number": "22222222", "gain": 3.0},
    "FrontCamera": {"serial_number": "33333333"},
}


class FakeServer:
    def __init__(self, files=("hostname/TEST.1-A/aind-behavior-vr-foraging/default",),
                 tools=TOOLS):
        self.files, self.tools, self.calls = list(files), tools, []

    def __call__(self, msg):
        self.calls.append(msg)
        m = msg["method"]
        if m == "initialize":
            result = {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}}
        elif m == "tools/list":
            result = {"tools": self.tools}
        elif m == "tools/call":
            p = msg["params"]
            assert p["name"] == "get_config"
            payload = {"environment": p["arguments"].get("environment", "dev"),
                       "value": FAKE_CAMERAS, "files": self.files, "problems": [],
                       "model": {"status": "ok"}}
            result = {"content": [{"type": "text", "text": json.dumps(payload)}]}
        else:
            raise AssertionError(m)
        return f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': result})}\n\n"


@pytest.fixture
def cfg():
    return load_config()


def test_set_value_is_refused_before_any_request():
    server = FakeServer()
    client = CanopyClient("http://fake", "dev", transport=server)
    with pytest.raises(WriteRefused):
        client.call("set_value", namespace="x", edits="[]")
    assert server.calls == []


def test_tool_not_marked_read_only_is_refused():
    tools = [t for t in TOOLS if t["name"] != "get_config"] + [{"name": "get_config"}]
    client = CanopyClient("http://fake", "dev", transport=FakeServer(tools=tools))
    with pytest.raises(WriteRefused):
        client.get_config("aind-behavior-vr-foraging")


def test_get_rig_cameras(cfg):
    server = FakeServer()
    rc = get_rig_cameras(cfg, "TEST.1-A", CanopyClient("http://fake", "dev", transport=server))
    assert rc.serials() == {"FaceCamera": "11111111", "SideCamera": "22222222",
                            "FrontCamera": "33333333"}
    assert rc.environment == "dev" and rc.problems == []
    assert all(c["exposure"] == 1000 for c in rc.cameras.values())
    args = server.calls[-1]["params"]["arguments"]
    assert args == {"namespace": "aind-behavior-vr-foraging", "scopes": "hostname=TEST.1-A",
                    "path": "triggered_camera_controller.cameras", "environment": "dev"}
    assert [c["method"] for c in server.calls] == ["initialize", "tools/list", "tools/call"]


def test_unknown_rig_is_an_error(cfg):
    server = FakeServer(files=[])
    with pytest.raises(CanopyError, match="no config"):
        get_rig_cameras(cfg, "TEST.9-Z", CanopyClient("http://fake", "dev", transport=server))


def test_defaults_from_installed_model_version(cfg):
    pytest.importorskip("aind_behavior_vr_foraging")
    from importlib.metadata import version
    rc = get_rig_cameras(cfg, "TEST.1-A", CanopyClient("http://fake", "dev", transport=FakeServer()))
    assert rc.defaults_source == f"aind-behavior-vr-foraging {version('aind-behavior-vr-foraging')}"


def test_incompatible_model_version_falls_back_to_rules(cfg, monkeypatch):
    import illum_cal.canopy as canopy

    def broken(*a, **k):
        raise KeyError("triggered_camera_controller")
    monkeypatch.setattr(canopy, "model_defaults", broken)
    rc = get_rig_cameras(cfg, "TEST.1-A", CanopyClient("http://fake", "dev", transport=FakeServer()))
    assert rc.defaults_source.startswith("config camera_rules (aind-behavior-vr-foraging")
    assert any("KeyError" in p for p in rc.problems)
    assert rc.cameras["FaceCamera"]["exposure"] == 1000
