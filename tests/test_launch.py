"""build_app (shared by `serve` and the clabe step), BackgroundServer, summary."""

import json
import urllib.request

import pytest

from illum_cal.config import REPO_ROOT, load_config
from illum_cal.launch import LaunchError, build_app
from illum_cal.server import BackgroundServer, page_url

EXAMPLES = REPO_ROOT / "examples"
needs_examples = pytest.mark.skipif(not list(EXAMPLES.glob("*.bmp")),
                                    reason="examples/*.bmp not present")


def post(url, path, body):
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def test_page_url():
    assert page_url("127.0.0.1", 8765) == "http://127.0.0.1:8765"
    assert page_url("0.0.0.0", 9000).endswith(":9000")
    assert "0.0.0.0" not in page_url("0.0.0.0", 9000)


def test_no_matching_images_is_a_launch_error(tmp_path):
    with pytest.raises(LaunchError, match="No images matched"):
        build_app(load_config(), "TEST.1-A", images=[str(tmp_path)], no_canopy=True)


@needs_examples
def test_background_server_summary_and_flat_results(tmp_path):
    app, system = build_app(load_config(), "TEST.1-A", images=[str(EXAMPLES / "14D*")],
                            no_canopy=True, results_dir=tmp_path, results_subdirs=False,
                            embedded=True)
    assert system is None and app.mode == "offline"
    summary = app.summary()
    assert summary["passed"] is False and set(summary["failing"]) == {"Face", "Side", "Front"}

    server = BackgroundServer(app, "127.0.0.1", 0)
    try:
        with urllib.request.urlopen(server.url + "/api/state") as r:
            assert json.loads(r.read())["embedded"] is True
        for name in ("FaceCamera", "SideCamera", "FrontCamera"):
            post(server.url, "/api/grab", {"camera": name, "auto": True})
            post(server.url, "/api/save", {"camera": name})
    finally:
        server.stop()
        app.close()

    summary = app.summary()
    assert set(summary["positions"]) == {"Face", "Side", "Front"}
    assert all(s["saved"] == 1 and s["passed"] is not None for s in summary["positions"].values())
    assert summary["passed"] == all(s["passed"] for s in summary["positions"].values())
    # flat: straight into the folder, no <rig>/<date>/
    assert len(list(tmp_path.glob("TEST.1-A-*.json"))) == 3
    with pytest.raises(OSError):   # server is stopped
        urllib.request.urlopen(server.url + "/api/state", timeout=2)


@needs_examples
def test_swapping_a_camera_resets_its_saved_result(tmp_path):
    app, _ = build_app(load_config(), "TEST.1-A", images=[str(EXAMPLES / "14D*")],
                       unassigned=True, no_canopy=True, results_dir=tmp_path)
    pool = sorted(app.pool)
    app.assign({"camera": pool[0], "position": "FrontCamera"})
    app.grab({"camera": "FrontCamera", "auto": True})
    app.save({"camera": "FrontCamera"})
    assert app.summary()["positions"]["Front"]["passed"] is not None
    app.assign({"camera": pool[1], "position": "FrontCamera"})   # swap
    assert app.summary()["positions"]["Front"]["passed"] is None


def test_serve_refuses_while_camera_program_runs(monkeypatch, capsys):
    """Live `serve` stops before opening anything while Bonsai or SpinView runs."""
    from illum_cal import cli, launch

    monkeypatch.setattr(launch, "running_camera_programs", lambda cfg: ["bonsai.exe"])
    monkeypatch.setattr(launch, "build_app", lambda *a, **k: pytest.fail("build_app called"))
    assert cli.main(["serve", "--no-browser", "--no-canopy"]) == 1
    assert "Close bonsai.exe first" in capsys.readouterr().err
