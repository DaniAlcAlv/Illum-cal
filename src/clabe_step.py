"""The illumination check as a clabe step (https://github.com/AllenNeuralDynamics/clabe).

    from illum_cal.clabe_step import illumination_check
    wf.step(illumination_check())          # after the session is registered

The step starts the web UI in this process and shows it with `ui.url` (inside
clabe's web UI, or in the browser from a terminal client). The operator checks
Face, Side and Front and saves each one, then clicks **Done**. If a position
did not pass, the step offers to go back to the cameras or to continue anyway
(with a warning). Whatever happens (Done, failure, cancel), the server is
stopped and the cameras are closed in this process, so they are free for the
next step (e.g. Bonsai, which re-applies the Canopy settings and TriggerMode).

Reports go straight into <session folder>/illum-cal/, plus summary.json; the
step returns the summary, which clabe records with the run.

Needs the `clabe` extra (aind-clabe).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from clabe import ui
from clabe.launcher import Launcher
from clabe.workflow import step_defaults

from .config import Config, load_config
from .launch import LaunchError, build_app, running_camera_programs
from .server import BackgroundServer

BACK = "Back to the cameras"
CONTINUE = "Continue anyway"
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


def camera_programs_closed(cfg: Config) -> Callable[[], None]:
    """A clabe check (for steps.preflight): fails while Bonsai or SpinView
    hold the cameras."""
    def camera_programs_closed() -> None:
        busy = running_camera_programs(cfg)
        if busy:
            raise RuntimeError(f"Close {', '.join(busy)} first: they hold the cameras. Then Retry.")
    return camera_programs_closed


def _failing_text(summary: dict) -> str:
    parts = []
    for pos in summary["failing"]:
        s = summary["positions"][pos]
        if s["passed"] is None:
            parts.append(f"{pos}: not saved")
        else:
            parts.append(f"{pos}: FAIL")
    return ", ".join(parts)


def illumination_check(*, config: str | Path | None = None,
                       rig: str | Callable[[Launcher], str | None] | None = None,
                       images: list[str] | None = None, unassigned: bool = False,
                       no_canopy: bool = False, serials: dict[str, str] | None = None,
                       results_subdir: str = "illum-cal", host: str | None = None,
                       port: int | None = None, title: str = "Illumination check"):
    """Build the step. It takes the built-in `launcher` and returns the summary
    (dict: passed, failing, positions -> camera, serial, saved, passed, report).

    Args:
        config: illum_cal.yaml (default: the repo's config).
        rig: rig id, or a function of the launcher returning it (default: env
            var aibs_rig_id).
        images: offline images instead of live cameras (to try the workflow).
        unassigned: with images, start with every position unknown.
        no_canopy: skip the Canopy lookup.
        serials: override serials, e.g. {"FaceCamera": "25354654"}.
        results_subdir: folder inside the clabe session folder.
        host, port: where the page listens (default: config `clabe`; 127.0.0.1,
            any free port). A non-local host lets another computer open the page:
            for testing only, as the page has no login.
    """

    @step_defaults(title=title)
    def illumination_check(launcher: Launcher) -> dict[str, Any]:
        cfg = load_config(config)
        rig_id = (rig(launcher) if callable(rig) else rig) or cfg.rig_id()
        results_dir = Path(launcher.session_directory) / results_subdir
        if not images:
            camera_programs_closed(cfg)()

        def log(msg: str) -> None:
            ui.notify(msg.strip(), ui.MessageLevel.WARNING)

        try:
            app, system = build_app(cfg, rig_id, images=images, unassigned=unassigned,
                                    no_canopy=no_canopy, serials=serials, log=log,
                                    results_dir=results_dir, results_subdirs=False,
                                    embedded=True)
        except LaunchError as e:
            raise RuntimeError(f"{e} Check the cameras, then Retry.") from e

        server = None
        try:
            bind = host or cfg.clabe.get("host", "127.0.0.1")
            server = BackgroundServer(app, bind, int(port if port is not None
                                                     else cfg.clabe.get("port", 0)))
            if bind not in LOCAL_HOSTS:
                ui.notify(f"The check page is open to the network at {server.url} "
                          "(no login): use this for testing only.", ui.MessageLevel.WARNING)
            while True:
                ui.url(server.url, title=f"Illumination check: {app.rig}",
                       caption="Check Face, Side and Front and save each one, then click Done. "
                               f"Page: {server.url}",
                       button_label="Done", field="illumination_check")
                summary = app.summary()
                if summary["passed"]:
                    break
                choice = ui.pick(f"Not every camera passed ({_failing_text(summary)}).",
                                 [BACK, CONTINUE], default=BACK, allow_none=False,
                                 field="illumination_check_failed")
                if choice == CONTINUE:
                    ui.notify(f"Illumination check: continuing with {_failing_text(summary)}.",
                              ui.MessageLevel.WARNING)
                    break
        finally:
            if server is not None:
                server.stop()
            app.close()            # frees the cameras
            if system is not None:
                system.close()

        results_dir.mkdir(parents=True, exist_ok=True)
        summary["continued_with_failures"] = not summary["passed"]
        (results_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
        return summary

    return illumination_check
