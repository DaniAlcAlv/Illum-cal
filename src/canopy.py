"""Read-only Canopy MCP client.

HARD RULE: Canopy is read only. This client calls only the tools in
READ_ONLY_TOOLS, and it also refuses any tool the server does not mark with
readOnlyHint. It has no way to call set_value. This module writes nothing to
disk (result reports include the camera's expected settings; see report.py).

Protocol: JSON-RPC 2.0 over HTTP POST, replies as SSE `data:` lines. The
server is stateless (no session header): `initialize`, then `tools/call`.
"""

from __future__ import annotations

import json
import types
import typing
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from .config import Config

READ_ONLY_TOOLS = frozenset({
    "get_config", "explain_field", "compare_rigs", "find_field", "read_file",
    "list_namespaces",
})

PROTOCOL_VERSION = "2025-03-26"


class CanopyError(RuntimeError):
    pass


class WriteRefused(CanopyError):
    """Raised for any attempt to call a tool outside the read-only allowlist."""


def _parse_sse(body: str) -> dict:
    """Return the JSON-RPC message from an SSE (or plain JSON) body."""
    data = [ln[5:].strip() for ln in body.splitlines() if ln.startswith("data:")]
    return json.loads(data[-1] if data else body)


class CanopyClient:
    def __init__(self, url: str, environment: str | None = None, timeout: float = 30,
                 transport=None):
        self.url = url
        self.environment = environment
        self.timeout = timeout
        self._post = transport or self._http_post
        self._id = 0
        self._initialized = False
        self._read_only: set[str] | None = None

    @classmethod
    def from_config(cls, cfg: Config, **kw) -> "CanopyClient":
        return cls(cfg.canopy["url"], cfg.canopy.get("environment"), **kw)

    # -- transport ---------------------------------------------------------
    def _http_post(self, payload: dict) -> str:
        req = urllib.request.Request(
            self.url, data=json.dumps(payload).encode(), method="POST",
            headers={"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream"})
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.read().decode("utf-8")

    def _rpc(self, method: str, params: dict | None = None) -> Any:
        self._id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            reply = _parse_sse(self._post(msg))
        except OSError as e:
            raise CanopyError(f"cannot reach Canopy at {self.url}: {e}") from e
        if "error" in reply:
            raise CanopyError(f"{method}: {reply['error']}")
        return reply["result"]

    def _ensure_init(self) -> None:
        if self._initialized:
            return
        self._rpc("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {},
                                 "clientInfo": {"name": "illum-cal", "version": "0.1"}})
        tools = self._rpc("tools/list").get("tools", [])
        self._read_only = {t["name"] for t in tools
                           if (t.get("annotations") or {}).get("readOnlyHint") is True}
        self._initialized = True

    # -- tools -------------------------------------------------------------
    def call(self, tool: str, **arguments) -> Any:
        """Call a read-only tool and return its parsed JSON payload."""
        if tool not in READ_ONLY_TOOLS:
            raise WriteRefused(f"{tool!r} is not an allowed read-only Canopy tool")
        self._ensure_init()
        if tool not in (self._read_only or set()):
            raise WriteRefused(f"server does not mark {tool!r} as read only")
        if self.environment and tool != "find_field":  # find_field has no environment
            arguments.setdefault("environment", self.environment)
        args = {k: v for k, v in arguments.items() if v is not None}
        result = self._rpc("tools/call", {"name": tool, "arguments": args})
        text = "".join(c.get("text", "") for c in result.get("content", [])
                       if c.get("type") == "text")
        if result.get("isError"):
            raise CanopyError(f"{tool}: {text}")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    def get_config(self, namespace: str, scopes: str | None = None,
                   path: str | None = None) -> dict:
        return self.call("get_config", namespace=namespace, scopes=scopes, path=path)


# -- cameras for a rig -------------------------------------------------------

@dataclass
class RigCameras:
    rig: str
    environment: str | None
    cameras: dict[str, dict[str, Any]]           # name -> expected settings
    canopy_set: dict[str, dict[str, Any]]        # name -> values Canopy sets
    defaults_source: str                         # where unset values come from
    problems: list[str] = field(default_factory=list)

    def serials(self) -> dict[str, str]:
        return {n: str(c.get("serial_number")) for n, c in self.cameras.items()}


def _unwrap(tp):
    """Optional[X] / Annotated[X, ...] -> X."""
    while True:
        origin = typing.get_origin(tp)
        if origin is typing.Annotated:
            tp = typing.get_args(tp)[0]
        elif origin in (typing.Union, types.UnionType):
            args = [a for a in typing.get_args(tp) if a is not type(None)]
            if len(args) != 1:
                return tp
            tp = args[0]
        else:
            return tp


MODEL_PACKAGE = "aind-behavior-vr-foraging"


def _installed_version(dist: str) -> str:
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version(dist)
    except PackageNotFoundError:
        return "(version unknown)"


def model_defaults(cameras: dict[str, Any], cameras_path: str) -> dict[str, dict[str, Any]]:
    """Validate the cameras through the pydantic rig model (the same values
    Bonsai applies). Uses whatever `aind-behavior-vr-foraging` version is
    installed on the computer. Raises ImportError if it is not installed."""
    from aind_behavior_vr_foraging.rig import AindVrForagingRig  # type: ignore
    from pydantic import TypeAdapter

    tp: Any = AindVrForagingRig
    for part in cameras_path.split("."):
        tp = _unwrap(tp.model_fields[part].annotation)
    validated = TypeAdapter(tp).validate_python(cameras)
    return {n: m.model_dump(mode="json") for n, m in validated.items()}


def rule_defaults(cameras: dict[str, Any], rules: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Fallback when the model package is missing: fill exposure/gain from the
    doc's camera rules. Gain left unset in Canopy is assumed 0."""
    out = {}
    for name, cam in cameras.items():
        c = {"exposure": rules.get("exposure_time_us"), "gain": 0.0}
        c.update(cam)
        out[name] = c
    return out


def get_rig_cameras(cfg: Config, rig: str, client: CanopyClient | None = None) -> RigCameras:
    client = client or CanopyClient.from_config(cfg)
    c = cfg.canopy
    path = c.get("cameras_path", "triggered_camera_controller.cameras")
    reply = client.get_config(c["namespace"], scopes=f"{c.get('scope_key', 'hostname')}={rig}",
                              path=path)
    env = reply.get("environment", client.environment)
    scope_dir = f"{c.get('scope_key', 'hostname')}/{rig}/"
    if not any(scope_dir in f for f in reply.get("files") or []):
        # Unknown rigs silently get the shared defaults (no serials).
        raise CanopyError(f"rig {rig!r} has no config in Canopy (environment {env})")
    raw = reply.get("value") or {}
    if not raw:
        raise CanopyError(f"Canopy has no cameras for {rig} at {path} (environment {env})")

    problems = [f"{p.get('path')}: {p.get('message')}" if isinstance(p, dict) else str(p)
                for p in reply.get("problems") or []]
    problems += [f"{n}: no serial_number in Canopy" for n, cam in raw.items()
                 if not cam.get("serial_number")]
    model = reply.get("model") or {}
    if model.get("status") not in (None, "ok"):
        problems.append(f"Canopy model check: {model.get('status')} {model.get('detail') or ''}")

    try:
        cameras = model_defaults(raw, path)
        source = f"{MODEL_PACKAGE} {_installed_version(MODEL_PACKAGE)}"
    except ImportError:
        cameras = rule_defaults(raw, cfg.camera_rules)
        source = "config camera_rules (model package not installed)"
    except Exception as e:   # installed version with a different rig model layout
        cameras = rule_defaults(raw, cfg.camera_rules)
        source = (f"config camera_rules ({MODEL_PACKAGE} "
                  f"{_installed_version(MODEL_PACKAGE)} could not be used)")
        problems.append(f"{MODEL_PACKAGE} model: {type(e).__name__}: {e}")

    return RigCameras(rig=rig, environment=reply.get("environment"), cameras=cameras,
                      canopy_set=raw, defaults_source=source, problems=problems)
