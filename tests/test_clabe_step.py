"""The clabe step, with a scripted operator (needs aind-clabe and examples/*.bmp)."""

import json
import urllib.request
from pathlib import Path

import pytest

clabe = pytest.importorskip("clabe")

from clabe import ui  # noqa: E402
from clabe.ui import ClientSession  # noqa: E402
from clabe.workflow import LocalClient, Run, RunStatus, Workflow  # noqa: E402

from illum_cal.clabe_step import BACK, CONTINUE, illumination_check  # noqa: E402
from illum_cal.config import REPO_ROOT  # noqa: E402

EXAMPLES = REPO_ROOT / "examples"
pytestmark = pytest.mark.skipif(not list(EXAMPLES.glob("*.bmp")),
                                reason="examples/*.bmp not present")
IMAGES = [str(EXAMPLES / "14D*")]


class FakeLauncher:
    def __init__(self, session_directory: Path):
        self.session_directory = session_directory


def post(url, path, body):
    req = urllib.request.Request(url + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read())


def save_all(url):
    for name in ("FaceCamera", "SideCamera", "FrontCamera"):
        post(url, "/api/grab", {"camera": name, "auto": True})
        post(url, "/api/save", {"camera": name})


class Operator:
    """A clabe Client: each `media` prompt (the page, "Done") runs the next
    action against the page; `pick` answers come from a list."""

    def __init__(self, on_page, picks=()):
        self.on_page, self.picks = list(on_page), list(picks)
        self.asked, self.notes, self.urls = [], [], []

    def ask(self, request):
        self.asked.append(request)
        if request.prompt_kind == "media":
            self.urls.append(str(request.source))
            action = self.on_page.pop(0)
            if isinstance(action, BaseException):
                raise action
            if action:
                action(str(request.source))
            return None
        if request.prompt_kind == "pick":
            return self.picks.pop(0)
        raise AssertionError(f"unexpected prompt {request.prompt_kind}")

    def cancel(self): pass
    def cancel_prompt(self): pass
    def notify(self, message, level=None): self.notes.append(message)
    def header(self, text): pass
    def close(self): pass


def run_step(step, op, session_dir):
    with ui.bind(ClientSession(op)):
        return step(launcher=FakeLauncher(session_dir))


def page_is_down(url):
    try:
        urllib.request.urlopen(url + "/api/state", timeout=2)
    except OSError:
        return True
    return False


def test_done_without_saving_then_back_then_continue(tmp_path):
    op = Operator(on_page=[None, save_all, None], picks=[BACK, CONTINUE, CONTINUE])
    summary = run_step(illumination_check(images=IMAGES, no_canopy=True, rig="TEST.1-A"),
                       op, tmp_path)
    picks = [r for r in op.asked if r.prompt_kind == "pick"]
    assert "Face: not saved" in picks[0].label      # first Done: nothing saved
    assert all(s["saved"] == 1 for s in summary["positions"].values())
    out = tmp_path / "illum-cal"
    assert json.loads((out / "summary.json").read_text())["positions"] == summary["positions"]
    assert len(list(out.glob("TEST.1-A-*.json"))) == 3
    assert summary["continued_with_failures"] == (not summary["passed"])
    assert page_is_down(op.urls[0])


def test_all_pass_needs_no_question(tmp_path, monkeypatch):
    import illum_cal.server as server
    monkeypatch.setattr(server.App, "summary", lambda self: {
        "rig": self.rig, "mode": self.mode, "passed": True, "failing": [], "positions": {},
        "unassigned": [], "canopy": {}})
    op = Operator(on_page=[None])
    summary = run_step(illumination_check(images=IMAGES, no_canopy=True), op, tmp_path)
    assert summary["passed"] and not [r for r in op.asked if r.prompt_kind == "pick"]


def test_cancel_stops_page_and_closes_cameras(tmp_path, monkeypatch):
    import illum_cal.server as server
    closed = []
    monkeypatch.setattr(server.App, "close", lambda self: closed.append(True))
    op = Operator(on_page=[ui.PromptCancelledError()])
    with pytest.raises(ui.PromptCancelledError):
        run_step(illumination_check(images=IMAGES, no_canopy=True), op, tmp_path)
    assert closed and page_is_down(op.urls[0])


def test_network_host_warns(tmp_path):
    op = Operator(on_page=[None], picks=[CONTINUE])
    run_step(illumination_check(images=IMAGES, no_canopy=True, host="0.0.0.0"), op, tmp_path)
    assert any("no login" in n for n in op.notes)
    assert "0.0.0.0" not in op.urls[0]


def test_runs_inside_a_clabe_workflow(tmp_path):
    wf = Workflow("illum-cal-test")
    wf.step(illumination_check(images=IMAGES, no_canopy=True, rig="TEST.1-A"))
    op = Operator(on_page=[save_all], picks=[CONTINUE])
    run = Run(wf, launcher=FakeLauncher(tmp_path))
    LocalClient(run, op).drive()
    assert run.status is RunStatus.COMPLETED
    assert (tmp_path / "illum-cal" / "summary.json").exists()
