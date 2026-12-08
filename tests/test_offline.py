"""Offline tests on examples/*.bmp (no camera, no Canopy)."""

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from illum_cal.analysis import analyze
from illum_cal.camera import FileCamera, load_mono8
from illum_cal.cli import main
from illum_cal.config import REPO_ROOT, load_config
from illum_cal.report import save_result
from illum_cal.roi import detect_gray_card, polygon_mask

EXAMPLES = REPO_ROOT / "examples"
ALL = sorted(EXAMPLES.glob("*.bmp"))

# examples/ is gitignored: these tests need a local copy of the images.
pytestmark = pytest.mark.skipif(not ALL, reason="examples/*.bmp not present")


@pytest.fixture(scope="module")
def cfg():
    return load_config()


def test_config_targets(cfg):
    assert set(cfg.cameras) == {"SideCamera", "FaceCamera", "FrontCamera"}
    assert cfg.camera_by_position("face").histogram_mean == (75, 110)
    assert cfg.camera_by_position("FrontCamera").histogram_std_max == 35
    assert cfg.canopy["environment"] == "dev"


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.stem)
def test_roi_is_on_card(path):
    """Detected polygon covers a big area and excludes the dark background."""
    img = load_mono8(path)
    poly = detect_gray_card(img)
    mask = polygon_mask(img.shape, poly)
    assert mask.mean() > 0.15
    assert np.percentile(img[mask], 1) > 30  # no background pixels inside


def test_known_pass_and_fail(cfg):
    """14B front before/after the LED fix: hotspot fails, fixed image passes."""
    target = cfg.camera_by_position("Front")
    results = {}
    for name in ("14B front bef", "14B front"):
        img = load_mono8(EXAMPLES / f"{name}.bmp")
        results[name] = analyze(img, detect_gray_card(img), target, cfg.analysis)
    assert results["14B front"].passed
    bef = results["14B front bef"]
    assert not bef.passed
    failed = {c.name for c in bef.checks if not c.passed}
    assert {"std", "saturation", "mode_mean_diff"} <= failed


def test_uniform_card_passes(cfg):
    img = np.full((540, 720), 100, np.uint8)
    poly = [(100, 100), (600, 100), (600, 400), (100, 400)]
    r = analyze(img, poly, cfg.camera_by_position("Side"), cfg.analysis)
    assert r.passed and r.stats.mean == 100 and r.stats.std == 0


def test_file_camera_cycles():
    cam = FileCamera(ALL[:2])
    a, b, c = cam.grab(), cam.grab(), cam.grab()
    assert a.shape == (540, 720) and a.dtype == np.uint8
    assert np.array_equal(a, c) and not np.array_equal(a, b)


def test_save_result(cfg, tmp_path):
    target = cfg.camera_by_position("Face")
    img = load_mono8(EXAMPLES / "14D face.bmp")
    poly = detect_gray_card(img)
    r = analyze(img, poly, target, cfg.analysis)
    out = save_result(tmp_path, "FRG.14-D", target, img, poly, r,
                      now=datetime(2026, 12, 7, 10, 30, 0))
    assert out == tmp_path / "FRG.14-D" / "2026-12-07" / "FRG.14-D-Face_103000.json"
    rep = json.loads(out.read_text())
    assert rep["passed"] is r.passed and rep["camera"] == "FaceCamera"
    assert (out.parent / "FRG.14-D-Face_103000.bmp").exists()
    assert (out.parent / "FRG.14-D-Face_103000_hist.png").exists()


def test_cli_exit_codes():
    assert main(["analyze", str(EXAMPLES / "14D face.bmp")]) == 0
    assert main(["analyze", str(EXAMPLES / "14B front bef.bmp")]) == 1
