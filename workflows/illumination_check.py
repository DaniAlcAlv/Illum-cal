"""Illumination check as a standalone clabe workflow.

    uv run clabe run workflows/illumination_check.py

1. Session: the rig id is the subject, plus the experimenter's name.
2. Preflight: Bonsai and SpinView must be closed (they hold the cameras).
3. Register: creates the session folder in config clabe.data_directory.
4. Illumination check: the web UI; reports go to <session folder>/illum-cal/.

To try it without cameras, set ILLUM_CAL_IMAGES to a folder or glob of gray-card
images named face/side/front (ILLUM_CAL_UNASSIGNED=1 starts with every position
unknown; ILLUM_CAL_NO_CANOPY=1 skips Canopy).
"""

import os
from pathlib import Path

from aind_behavior_services.session import Session
from clabe import steps, ui
from clabe.launcher import Launcher
from clabe.workflow import Workflow

from illum_cal.clabe_step import camera_programs_closed, illumination_check
from illum_cal.config import load_config

CONFIG = os.environ.get("ILLUM_CAL_CONFIG")
CFG = load_config(CONFIG)
IMAGES = [os.environ["ILLUM_CAL_IMAGES"]] if os.environ.get("ILLUM_CAL_IMAGES") else None

wf = Workflow("illum-cal")


@wf.step(title="Session")
def session(launcher: Launcher) -> Session:
    """The rig is the subject of a calibration session."""
    rig = CFG.rig_id() or ui.text(
        f"Rig id (env var {CFG.canopy.get('rig_id_env_var', 'aibs_rig_id')} is not set)", field="rig")
    experimenter = []
    while not experimenter:
        experimenter = ui.text("Experimenter name(s)", field="experimenter").replace(",", " ").split()
    try:
        commit = launcher.repository.head.commit.hexsha
    except Exception:  # no commits yet
        commit = None
    settings = launcher.settings
    return Session(subject=rig, experiment="illum-cal", experimenter=experimenter,
                   commit_hash=commit, allow_dirty_repo=settings.debug_mode or settings.allow_dirty,
                   skip_hardware_validation=settings.skip_hardware_validation)


if not IMAGES:
    wf.step(steps.preflight(camera_programs_closed(CFG)))


@wf.step(title="Register session", irreversible=True)
def register(launcher: Launcher, session: Session) -> Path:
    launcher.register_session(session, CFG.clabe.get("data_directory", "C:/Data"))
    return launcher.session_directory


wf.step(illumination_check(config=CONFIG, rig=lambda launcher: launcher.session.subject,
                           images=IMAGES,
                           unassigned=os.environ.get("ILLUM_CAL_UNASSIGNED") == "1",
                           no_canopy=os.environ.get("ILLUM_CAL_NO_CANOPY") == "1"))
