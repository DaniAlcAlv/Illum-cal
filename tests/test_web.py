"""Web app (server.App + HTTP handler) and settings check, offline."""

import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from illum_cal.camera import FileCamera
from illum_cal.config import REPO_ROOT, load_config
from illum_cal.server import App, make_handler
from illum_cal.settings_check import check_settings

EXAMPLES = REPO_ROOT / "examples"
RULES = load_config().camera_rules
EXPECTED = {"serial_number": "11111111", "exposure": 1000, "gain": 3.0, "gamma": None,
            "binning": 1, "region_of_interest": {"x": 0, "y": 0, "width": 720, "height": 540}}


# -- settings check ----------------------------------------------------------

def test_settings_offline_only_info():
    w = check_settings(EXPECTED, None, RULES)
    assert [x.source for x in w] == ["info"]


def test_settings_canopy_vs_rules():
    w = check_settings({**EXPECTED, "exposure": 2000, "gain": 8, "gamma": 0.5}, None, RULES)
    assert {x.field for x in w if x.source == "canopy-vs-rules"} == {"exposure", "gain", "gamma"}


def test_settings_live_mismatch():
    live = {"exposure": 1000.4, "gain": 0.0, "exposure_auto": "Continuous", "gain_auto": "Off",
            "gamma_enabled": False, "gamma": 0.8,
            "region_of_interest": {"x": 0, "y": 0, "width": 640, "height": 540}}
    w = check_settings(EXPECTED, live, RULES)
    got = {(x.source, x.field) for x in w}
    assert got == {("camera-vs-canopy", "gain"),
                   ("camera-vs-canopy", "region_of_interest.width"),
                   ("camera-vs-rules", "exposure_auto")}


def test_settings_all_good():
    live = {"exposure": 1000, "gain": 3.0, "exposure_auto": "Off", "gain_auto": "Off",
            "gamma_enabled": False, "binning": 1,
            "region_of_interest": {"x": 0, "y": 0, "width": 720, "height": 540}}
    assert check_settings(EXPECTED, live, RULES) == []


# -- web app -------------------------------------------------------------------

needs_examples = pytest.mark.skipif(not list(EXAMPLES.glob("*.bmp")),
                                    reason="examples/*.bmp not present")


@pytest.fixture
def server(tmp_path):
    cfg = load_config()
    cfg = cfg.__class__(**{**cfg.__dict__, "results_dir": tmp_path})
    cams = {"FrontCamera": FileCamera([EXAMPLES / "14B front bef.bmp", EXAMPLES / "14B front.bmp"],
                                      cycle=False)}
    app = App(cfg, "TEST.1-A", cams, {"FrontCamera": EXPECTED}, canopy_info={"environment": "dev"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def call(path, body=None):
        req = urllib.request.Request(base + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    yield call, tmp_path
    httpd.shutdown()
    httpd.server_close()


@needs_examples
def test_web_flow(server):
    call, results = server
    status, page = call("/")
    assert status == 200 and b"illum-cal" in page

    state = json.loads(call("/api/state")[1])
    avail = {c["name"]: c["available"] for c in state["cameras"]}
    assert avail == {"SideCamera": False, "FaceCamera": False, "FrontCamera": True}

    r = json.loads(call("/api/grab", {"camera": "FrontCamera", "auto": True})[1])
    assert r["image"].startswith("data:image/jpeg;base64,")
    assert len(r["polygon"]) == 4 and r["result"]["passed"] is False  # hotspot image

    r = json.loads(call("/api/next", {"camera": "FrontCamera"})[1])
    assert r["source"].endswith("14B front.bmp") and r["result"]["passed"] is True

    poly = [[300, 200], [400, 200], [400, 300], [300, 300]]
    r = json.loads(call("/api/analyze", {"camera": "FrontCamera", "polygon": poly})[1])
    assert r["polygon"] == poly and r["result"]["stats"]["n_pixels"] > 9000

    r = json.loads(call("/api/save", {"camera": "FrontCamera", "polygon": poly})[1])
    saved = json.loads(open(r["path"]).read())
    assert saved["roi_polygon"] == poly and saved["rig"] == "TEST.1-A"
    assert saved["canopy_settings"] == EXPECTED and saved["canopy"] == {"environment": "dev"}
    assert str(results) in r["path"]


@needs_examples
def test_web_errors(server):
    call, _ = server
    assert call("/api/grab", {"camera": "Nope"})[0] == 400
    assert call("/api/grab", {"camera": "SideCamera"})[0] == 409
    assert call("/api/analyze", {"camera": "FrontCamera"})[0] == 400  # no frame yet
    call("/api/grab", {"camera": "FrontCamera"})
    assert call("/api/analyze", {"camera": "FrontCamera", "polygon": [[1, 2]]})[0] == 400
    assert call("/nope")[0] == 404
