# illum-cal

Checks the IR illumination and camera setup on VR-Foraging rigs. It measures the histogram of a gray card in each camera's image and compares it with the targets for that camera.

It automates the manual procedure (SpinView → save .bmp → ImageJ polygon → histogram → compare → adjust → repeat): it finds the gray card, computes the statistics, and says PASS or FAIL with a reason.

## Install

Requires Python 3.12 on Windows.

```powershell
uv venv --python 3.12 .venv
uv pip install --python .venv -e ".[dev,model,live,clabe]"
```

Extras:
- `model`: installs `aind-behavior-vr-foraging`, which fills in the camera settings that Canopy doesn't set, using the same defaults Bonsai applies. It isn't pinned. On a rig, the tool uses the version already installed there: leave out `model` when installing into an environment that already has the package. The version used is shown in the UI and saved in each report. Without the package, or if the installed version's rig model doesn't fit, those settings come from `camera_rules` in the config.
- `live`: installs pythonnet, which loads the Spinnaker .NET API.
- `clabe`: installs `aind-clabe[frontend]` (clabe plus its web UI and terminal UI), to run the check as a clabe workflow (see [In clabe](#in-clabe)).

Live capture uses the Spinnaker SDK **1.29.0.5** that is already installed on the rigs (through `SpinnakerNET_v140.dll` and pythonnet)

## Use

### Browser UI

```powershell
.venv\Scripts\illum-cal serve                               # live cameras of this rig (aibs_rig_id)
.venv\Scripts\illum-cal serve --images C:\path\to\bmps     # opens http://localhost:8765
.venv\Scripts\illum-cal serve --images "examples/14B*" --rig FRG.14-B
```

**Without a terminal:** double-click `illum-cal.bat` in the repo folder (or a desktop shortcut to it: right-click it, *Show more options* › *Send to* › *Desktop (create shortcut)*). It runs `illum-cal serve` with the live cameras and opens the page; close the window to stop it. It takes the same options (`illum-cal.bat --images examples --no-canopy`). When something fails the window stays open so you can read the message.

With live cameras, `serve` refuses to start while a program in `capture.camera_programs` (config) is running, as the clabe workflow does.

1. Pick a camera on the left. The page shows its lens, aperture, focus range and targets, plus the settings Canopy expects and any warnings.
2. The gray card is outlined automatically. Drag the red corners to adjust the outline; **Auto-detect card** resets it.
3. **▶ Live** keeps grabbing frames (about 4 per second) and updates the histogram and the PASS/FAIL checks. Adjust the aperture or the IR light until every check passes.
4. **Adjust camera** (live cameras only), under the histogram:
   - It lists the settings that differ from Canopy (exposure, auto exposure and auto gain, gamma, binning, ADC bit depth, ROI). Without Canopy, it compares with the doc's rules.
   - **Match Canopy** sets them. They aren't restored afterwards: Bonsai applies the Canopy values at the start of every session anyway.
   - The **gain slider** goes from 0 to `gain_max` × `gain_slider_max_factor` (`camera_rules` in the config). It has marks at the Canopy gain and at the recommended maximum (`gain_max`), and turns auto gain off.
   - If you save with a gain that differs from Canopy, the report says to update Canopy. The tool never writes to Canopy.
5. **Save & next camera** saves the image, histogram plot and JSON report to `results/<rig>/<date>/` (in clabe: to the session folder), then moves to the next camera that hasn't been saved. The report lists the settings that were changed (`camera_changes`: original and new value).

By default the server listens on `127.0.0.1` only (`--host` changes that; the page has no login).

- **Live** (default): each camera is opened by the serial number Canopy gives for this rig. `--serial FaceCamera=25354654` overrides a serial. **Close Bonsai and SpinView first**, because only one program can open a camera. Selecting another camera closes the previous one.
- **Offline** (`--images`): each camera gets the images whose file name contains face, side or front, and **Next image** steps through them.

**If Canopy is unavailable** (it's down, the rig isn't in Canopy, or no rig id is set), the program still starts with every connected camera. Cameras that don't match a Canopy serial are listed under **Position unknown**, by serial number:

1. Click one to preview it. The page shows its statistics but no PASS/FAIL, because the targets depend on the position.
2. Identify it from the image, then pick Face, Side or Front in its **Assign as** menu. It then gets that position's targets. Assigning a camera to a position that already has one sends the old one back to the list, and **unassign** does the same.
3. Saving needs a position. The report records how the camera was matched (`camera_assignment`: `canopy` or `manual`, plus its serial).

If Canopy lists a different serial for a position than the camera you assigned, the settings panel warns about it.

Other options: `--port`, `--no-browser`, `--no-canopy`, and `--unassigned` (with `--images`: start with every position unknown, to try the assign flow).

### In clabe

The check also runs as a [clabe](https://github.com/AllenNeuralDynamics/clabe) workflow (install with the `clabe` extra):

```powershell
uv run clabe run workflows/illumination_check.py
```

Run it from a clean commit. Before starting, clabe refuses a repository with uncommitted changes unless you pass `--allow-dirty`.

1. **Session:** the rig id is the subject. You enter the experimenter's name.
2. **Preflight:** fails until Bonsai and SpinView are closed (`capture.camera_programs` in the config). Close them, then Retry.
3. **Register session:** creates the session folder in `clabe.data_directory` (config).
4. **Illumination check:** clabe shows the same page, inside its web UI or in the browser. Check and save each camera, then click **Done**. If a camera wasn't saved or didn't pass, clabe asks whether to go back to the cameras or continue anyway (with a warning).

The reports and a `summary.json` go into `<session folder>/illum-cal/`. The step also returns the summary, so clabe records it with the run. Whatever ends the step (Done, an error or a cancel), the page is stopped and the cameras are closed inside the clabe process, so they are free for the next program (e.g. Bonsai).

To try it without cameras: `$env:ILLUM_CAL_IMAGES="examples/14D*"; $env:ILLUM_CAL_NO_CANOPY="1"` (add `$env:ILLUM_CAL_UNASSIGNED="1"` to try the assign flow).

The step can be added to another clabe workflow. Run it before Bonsai opens the cameras:

```python
from illum_cal.clabe_step import illumination_check
wf.step(illumination_check())     # needs a registered session (writes to its folder)
```

`clabe.host` and `clabe.port` (config) set where the page listens. A local address keeps it on the rig; for testing from another computer, set `clabe.host: 0.0.0.0`. The page has no login, and clabe warns when it is open to the network.

### Check live camera settings

```powershell
.venv\Scripts\illum-cal check-settings
```

This reads every camera's settings and compares them with Canopy and the doc's rules: exposure, auto exposure and auto gain, gain, gamma, binning, pixel format, ADC bit depth and ROI. It changes nothing. The exit code is 1 if there's any warning. A mismatch usually means the camera was power-cycled since Bonsai last applied the Canopy settings.

### Check the rig's cameras in Canopy

```powershell
.venv\Scripts\illum-cal cameras                  # rig from env var aibs_rig_id
.venv\Scripts\illum-cal cameras --rig FRG.14-A
```

Example output:

```
FRG.14-A  (Canopy environment dev; defaults from config camera_rules (model package not installed))
  FaceCamera: serial 25354654  gain 3.0  exposure 1000   [set in Canopy: gain, region_of_interest, serial_number, video_writer]
  ...
```

Prints each camera's serial number and expected settings. Fields that Canopy doesn't set come from the `aind-behavior-vr-foraging` model, if that package is installed. Otherwise they come from `camera_rules` in the config, and the first line says so.

### Analyze a gray-card image

```powershell
.venv\Scripts\illum-cal analyze "C:\path\FRG14B_front.bmp" --camera Front
.venv\Scripts\illum-cal analyze *.bmp --rig FRG.14-B --save
```

Example output (the limits come from the config):

```
14B front bef.bmp  [Front]  FAIL  mean=178.0 std=83.9 mode=254 sat=50.84%
    - mean: 178 (want 90-120) -> too bright: close aperture or lower IR
    - std: 83.9 (want < 35.0) -> illumination not uniform: check LED position / hotspots
```

- `--camera` takes `Face`, `Side` or `Front`. Without it, the camera is guessed from the file name.
- `--polygon "[[x,y],...]"` overrides the automatic gray-card outline.
- `--save` writes the image, a histogram plot and a JSON report to `results/<rig>/<date>/`. Every attempt is kept.
- The exit code is 0 if every image passes, 1 if any fails, and 2 for a usage error.

## Checks

The gray card is detected automatically. The statistics are computed only inside its outline, which is shrunk toward its center so the card's edges are excluded (`margin_fraction` in `src/roi.py`).

| Check | Limit, in `config/illum_cal.yaml` |
|---|---|
| Mean | within `histogram_mean`, per camera (`cameras`) |
| Std dev | below `histogram_std_max`, per camera (`cameras`) |
| \|mode − mean\| | below `analysis.mode_mean_max_diff` |
| Saturated pixels | at most `analysis.saturation_max_fraction` of the pixels at or above `analysis.saturation_level` |

Each failed check says why and what to adjust (e.g. "too bright: close aperture or lower IR").

## Configuration

`config/illum_cal.yaml` holds:
- `canopy`: the endpoint, the environment, and where the cameras are in the rig config
- `capture`: the Spinnaker DLL folder, the TriggerMode policy, the grab timeout, and the programs that hold the cameras (Bonsai, SpinView)
- `camera_rules`: the doc's rules for every camera (exposure, auto exposure and auto gain, maximum recommended gain, gamma), and the gain slider's range (`gain_max` × `gain_slider_max_factor`)
- `cameras`: per camera: position, lens, aperture, focus range, IR filter, and the histogram targets (`histogram_mean`, `histogram_std_max`)
- `analysis`: the limits that apply to every camera (mode − mean, saturation)
- `clabe`: the data folder for session folders, and the address the page listens on in clabe

## Rules the tool follows

- **Canopy is read only.** The client can only call read tools (`get_config`, `explain_field`, ...), and it refuses any tool the server doesn't mark as read only. The only Canopy data saved is each camera's expected settings, inside its result report.
- **Camera settings change only when the operator asks** (**Match Canopy**, gain slider). Only an allowlist of nodes can be written: the matched settings, Gain and TriggerMode. The pixel format is never written. `check-settings` and `analyze` never change anything.
- **TriggerMode is set Off when needed.** Rig cameras are hardware-triggered, and with Bonsai closed there are no triggers. So if a triggered camera gives no frame, TriggerMode is set to Off. Set `capture.trigger_policy: never` to leave TriggerMode alone.
- **Nothing is restored.** Bonsai applies the Canopy settings and turns TriggerMode back on at the start of every behavior session. Every change is recorded in the report (`camera_changes`: original and new value).
- **The Spinnaker SDK is used as installed** (1.29.0.5, `SpinnakerNET_v140.dll`). Nothing is installed or upgraded. Only Mono8 cameras are supported, and the pixel format is not changed.

## Develop

```powershell
.venv\Scripts\python -m pytest
```

The clabe step tests need `aind-clabe`, and they are skipped without it. The image tests need the example images in `examples/*.bmp`. They are not in the repo, and the image tests are skipped if they're missing. The Canopy tests use a fake server with made-up data. The Spinnaker tests use a fake SDK, and they check that only allowlisted nodes are written (never the pixel format), in a safe order, and that every change is recorded.

Code is in `src/`, imported as `illum_cal`:

| Module | Job |
|---|---|
| `config.py` | loads the config |
| `roi.py` | detects the gray card |
| `analysis.py` | computes histogram statistics and pass/fail |
| `report.py` | saves results |
| `camera.py` | camera backends (`FileCamera` for offline use) |
| `canopy.py` | read-only Canopy client |
| `spinnaker.py` | live cameras (Spinnaker .NET via pythonnet): read settings, grab frames, match settings, set gain and TriggerMode Off (allowlisted nodes) |
| `settings_check.py` | compares settings: Canopy vs the doc's rules vs the live camera; what Match Canopy would change |
| `server.py`, `static/index.html` | the browser UI (standard-library HTTP server, one HTML page) |
| `launch.py` | sets up the check (Canopy lookup, live cameras or images) for `serve` and clabe |
| `clabe_step.py` | the clabe step (`illumination_check`); `workflows/illumination_check.py` is the standalone workflow |
| `cli.py` | the `illum-cal` command |
