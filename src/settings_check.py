"""Compare camera settings: Canopy (expected) vs the doc's rules vs the live camera.

Warnings only; nothing here ever blocks a capture or changes a setting.
Live settings use Canopy field names (exposure, gain, gamma, binning,
region_of_interest...) plus exposure_auto, gain_auto, gamma_enabled; the
camera backend is responsible for that translation.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

POWER_CYCLE_HINT = ("Bonsai applies the Canopy settings at session start; a camera "
                    "that was power-cycled since then can differ.")


@dataclass
class SettingWarning:
    source: str   # "canopy-vs-rules", "camera-vs-canopy", "camera-vs-rules", "info"
    field: str
    message: str

    def to_dict(self) -> dict:
        return asdict(self)


def _num_eq(a: Any, b: Any, rel: float = 0.01, abs_: float = 0.05) -> bool:
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return a == b
    return abs(a - b) <= max(abs_, rel * max(abs(a), abs(b)))


def _enum_name(value: Any, enum_name: str) -> str | None:
    """Canopy stores pixel_format / adc_bit_depth as enum numbers: get the name."""
    if value is None or isinstance(value, str):
        return value
    try:
        from aind_behavior_services.rig import cameras  # type: ignore
        return getattr(cameras, enum_name)(int(value)).name
    except Exception:
        return {"SpinnakerCameraPixelFormat": {0: "MONO8"},
                "SpinnakerCameraAdcBitDepth": {0: "ADC8BIT", 1: "ADC10BIT", 2: "ADC12BIT"}
                }.get(enum_name, {}).get(int(value))


def _norm(name: str | None) -> str | None:
    """'MONO8' / 'Mono8' -> 'mono8'; 'ADC8BIT' / 'Bit8' -> 'bit8'."""
    if name is None:
        return None
    n = str(name).lower().replace("_", "")
    if n.startswith("adc") and n.endswith("bit"):
        n = "bit" + n[3:-3]
    return n


def check_settings(expected: dict[str, Any] | None, live: dict[str, Any] | None,
                   rules: dict[str, Any]) -> list[SettingWarning]:
    w: list[SettingWarning] = []
    exp_us = rules.get("exposure_time_us")
    gain_max = rules.get("gain_max")

    if expected is None:
        w.append(SettingWarning("info", "*", "No Canopy settings for this camera."))
    else:
        if exp_us is not None and not _num_eq(expected.get("exposure"), exp_us):
            w.append(SettingWarning("canopy-vs-rules", "exposure",
                                    f"Canopy exposure {expected.get('exposure')} µs, doc requires {exp_us} µs."))
        g = expected.get("gain")
        if g is not None and gain_max is not None and float(g) > gain_max:
            w.append(SettingWarning("canopy-vs-rules", "gain",
                                    f"Canopy gain {g} is above the doc's maximum {gain_max}."))
        gm = expected.get("gamma")
        if gm is not None and not _num_eq(gm, rules.get("gamma", 1)):
            w.append(SettingWarning("canopy-vs-rules", "gamma",
                                    f"Canopy gamma {gm}; doc requires {rules.get('gamma', 1)} or disabled."))

    if live is None:
        w.append(SettingWarning("info", "*", "Live camera settings not read (offline image)."))
        return w

    if expected is not None:
        for key in ("exposure", "gain", "gamma", "binning"):
            if key in live and key in expected and expected[key] is not None \
                    and not _num_eq(live[key], expected[key]):
                w.append(SettingWarning("camera-vs-canopy", key,
                                        f"Camera {key} {live[key]} differs from Canopy {expected[key]}. "
                                        + POWER_CYCLE_HINT))
        for key, enum in (("pixel_format", "SpinnakerCameraPixelFormat"),
                          ("adc_bit_depth", "SpinnakerCameraAdcBitDepth")):
            want = _enum_name(expected.get(key), enum)
            if live.get(key) is not None and want is not None and _norm(live[key]) != _norm(want):
                w.append(SettingWarning("camera-vs-canopy", key,
                                        f"Camera {key} {live[key]} differs from Canopy {want}. "
                                        + POWER_CYCLE_HINT))
        roi_l, roi_e = live.get("region_of_interest"), expected.get("region_of_interest")
        if roi_l and roi_e:
            for k in ("width", "height", "x", "y"):
                # Canopy width/height 0 means "full sensor": skip those.
                if k in ("width", "height") and not roi_e.get(k):
                    continue
                if roi_e.get(k) is not None and roi_l.get(k) is not None and roi_l[k] != roi_e[k]:
                    w.append(SettingWarning("camera-vs-canopy", f"region_of_interest.{k}",
                                            f"Camera ROI {k} {roi_l[k]} differs from Canopy {roi_e[k]}."))

    for key, want in (("exposure_auto", rules.get("exposure_auto")),
                      ("gain_auto", rules.get("gain_auto"))):
        if want is not None and key in live and str(live[key]) != str(want):
            w.append(SettingWarning("camera-vs-rules", key,
                                    f"Camera {key} is {live[key]}; doc requires {want}."))
    if exp_us is not None and "exposure" in live and not _num_eq(live["exposure"], exp_us):
        w.append(SettingWarning("camera-vs-rules", "exposure",
                                f"Camera exposure {live['exposure']} µs; doc requires {exp_us} µs."))
    if gain_max is not None and "gain" in live and float(live["gain"]) > gain_max:
        w.append(SettingWarning("camera-vs-rules", "gain",
                                f"Camera gain {live['gain']} is above the doc's maximum {gain_max}."))
    if live.get("gamma_enabled") and "gamma" in live \
            and not _num_eq(live["gamma"], rules.get("gamma", 1)):
        w.append(SettingWarning("camera-vs-rules", "gamma",
                                f"Camera gamma {live['gamma']} is enabled; doc requires {rules.get('gamma', 1)} or disabled."))
    if live.get("trigger_mode_during_capture"):
        w.append(SettingWarning("info", "trigger_mode",
                                f"TriggerMode is {live['trigger_mode']}; set to "
                                f"{live['trigger_mode_during_capture']} while capturing "
                                "(no triggers) and restored when done."))
    return w
