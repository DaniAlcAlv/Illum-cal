"""Command line.

illum-cal analyze <image> [--camera Face|Side|Front] [--save]
illum-cal cameras [--rig FRG.14-A]     (read-only Canopy lookup, printed only)
illum-cal serve [--images DIR|FILES]   (web UI at http://localhost:8765; live cameras by default)
illum-cal check-settings [--rig ...]   (read live camera settings, compare with Canopy and rules)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .analysis import analyze
from .camera import load_mono8
from .config import load_config
from .launch import guess_position
from .report import save_result
from .roi import detect_gray_card


def cmd_analyze(args) -> int:
    cfg = load_config(args.config)
    rig = args.rig or cfg.rig_id() or "unknown-rig"
    any_fail = False
    for p in map(Path, args.images):
        position = args.camera or guess_position(p)
        if not position:
            print(f"{p}: cannot guess camera from file name; pass --camera", file=sys.stderr)
            return 2
        target = cfg.camera_by_position(position)
        img = load_mono8(p)
        poly = json.loads(args.polygon) if args.polygon else detect_gray_card(img)
        result = analyze(img, poly, target, cfg.analysis)
        any_fail |= not result.passed

        s = result.stats
        print(f"{p.name}  [{target.position}]  {'PASS' if result.passed else 'FAIL'}  "
              f"mean={s.mean:.1f} std={s.std:.1f} mode={s.mode} sat={s.saturated_fraction:.2%}")
        for c in result.checks:
            if not c.passed:
                print(f"    - {c.name}: {c.value:.3g} (want {c.limit}) -> {c.reason}")
        if args.save:
            out = save_result(cfg.results_dir, rig, target, img, poly, result, source=str(p))
            print(f"    saved {out}")
    return 1 if any_fail else 0


def cmd_cameras(args) -> int:
    from .canopy import CanopyError, get_rig_cameras

    cfg = load_config(args.config)
    rig = args.rig or cfg.rig_id()
    if not rig:
        print(f"No rig id: set env var {cfg.canopy.get('rig_id_env_var')} or pass --rig",
              file=sys.stderr)
        return 2
    try:
        rc = get_rig_cameras(cfg, rig)
    except CanopyError as e:
        print(f"Canopy: {e}", file=sys.stderr)
        return 1
    print(f"{rc.rig}  (Canopy environment {rc.environment}; defaults from {rc.defaults_source})")
    for name, cam in rc.cameras.items():
        set_keys = sorted(rc.canopy_set.get(name, {}))
        print(f"  {name}: serial {cam.get('serial_number')}  gain {cam.get('gain')}  "
              f"exposure {cam.get('exposure')}   [set in Canopy: {', '.join(set_keys)}]")
    for p in rc.problems:
        print(f"  ! {p}")
    return 0


def _parse_serials(items: list[str] | None) -> dict[str, str]:
    out = {}
    for item in items or []:
        name, _, serial = item.partition("=")
        if not serial:
            raise SystemExit(f"--serial expects NAME=SERIAL, got {item!r}")
        out[name] = serial
    return out


def cmd_serve(args) -> int:
    from .launch import LaunchError, build_app, running_camera_programs
    from .server import serve

    cfg = load_config(args.config)
    rig = args.rig or cfg.rig_id()
    if not args.images:
        busy = running_camera_programs(cfg)
        if busy:
            print(f"Close {', '.join(busy)} first: they hold the cameras.", file=sys.stderr)
            return 1
    try:
        app, _system = build_app(cfg, rig, images=args.images, unassigned=args.unassigned,
                                 no_canopy=args.no_canopy, serials=_parse_serials(args.serial))
    except LaunchError as e:
        print(e, file=sys.stderr)
        if not args.images:
            print("Use --images for offline images.", file=sys.stderr)
        return 2 if args.images else 1
    serve(app, host=args.host, port=args.port, open_browser=not args.no_browser)
    return 0


def cmd_check_settings(args) -> int:
    from .launch import canopy_lookup, live_cameras
    from .settings_check import check_settings
    from .spinnaker import CameraError, SpinnakerUnavailable

    cfg = load_config(args.config)
    rig = args.rig or cfg.rig_id()
    expected, info = canopy_lookup(cfg, rig)
    try:
        system, cameras, unassigned, missing, connected = live_cameras(
            cfg, expected, _parse_serials(args.serial))
    except SpinnakerUnavailable as e:
        print(f"Spinnaker: {e}", file=sys.stderr)
        return 1
    print(f"{rig or 'unknown-rig'}: connected cameras {connected or 'none'}")
    for m in missing:
        print(f"  ! {m}")
    n_warn = 0
    try:
        todo = list(cameras.items()) + [(f"SN {c.serial} (position unknown)", c)
                                        for c in unassigned]
        for name, cam in todo:
            try:
                live = cam.read_settings()
            except CameraError as e:
                print(f"{name} ({cam.serial}): {e}")
                n_warn += 1
                continue
            finally:
                cam.close()
            ws = [w for w in check_settings(expected.get(name), live, cfg.camera_rules)
                  if w.source != "info"]
            n_warn += len(ws)
            print(f"{name} ({cam.serial}): exposure {live.get('exposure')} gain {live.get('gain')} "
                  f"gamma {'on' if live.get('gamma_enabled') else 'off'} "
                  f"{live.get('pixel_format')} trigger {live.get('trigger_mode')}  "
                  f"{'OK' if not ws else f'{len(ws)} warning(s)'}")
            for w in ws:
                print(f"    - {w.message}")
    finally:
        system.close()
    return 1 if (n_warn or missing) else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="illum-cal")
    ap.add_argument("--config", help="path to illum_cal.yaml")
    sub = ap.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze", help="analyze gray-card image(s) offline")
    a.add_argument("images", nargs="+")
    a.add_argument("--camera", help="Face, Side or Front (default: guess from file name)")
    a.add_argument("--rig", help="rig id (default: env aibs_rig_id)")
    a.add_argument("--polygon", help='JSON polygon, e.g. "[[x,y],...]" (default: auto-detect)')
    a.add_argument("--save", action="store_true", help="save image, plot and JSON to results/")
    a.set_defaults(func=cmd_analyze)

    c = sub.add_parser("cameras", help="show the rig's cameras from Canopy (read only)")
    c.add_argument("--rig", help="rig id (default: env aibs_rig_id)")
    c.set_defaults(func=cmd_cameras)

    w = sub.add_parser("serve", help="start the web UI")
    w.add_argument("--images", nargs="+", help="offline images: folder(s), files or globs")
    w.add_argument("--rig", help="rig id (default: env aibs_rig_id)")
    w.add_argument("--port", type=int, default=8765)
    w.add_argument("--host", default="127.0.0.1", help="bind address (default: local only)")
    w.add_argument("--no-browser", action="store_true", help="do not open a browser")
    w.add_argument("--no-canopy", action="store_true", help="skip the Canopy lookup")
    w.add_argument("--unassigned", action="store_true",
                   help="with --images: start with positions unknown (to try the assign flow)")
    w.add_argument("--serial", nargs="+", metavar="NAME=SERIAL",
                   help="override serials, e.g. FaceCamera=25354654")
    w.set_defaults(func=cmd_serve)

    k = sub.add_parser("check-settings",
                       help="read live camera settings and compare with Canopy and the doc's rules")
    k.add_argument("--rig", help="rig id (default: env aibs_rig_id)")
    k.add_argument("--serial", nargs="+", metavar="NAME=SERIAL", help="override serials")
    k.set_defaults(func=cmd_check_settings)

    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
