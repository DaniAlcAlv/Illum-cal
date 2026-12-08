"""Camera backends.

`FileCamera` replays .bmp files for offline development and tests.
`SpinnakerNetCamera` (pythonnet + SpinnakerNET_v140.dll, SDK 1.29) comes in
phase 5; it must never change settings except TriggerMode (restored on close).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

import numpy as np
from PIL import Image


class Camera(Protocol):
    serial: str

    def read_settings(self) -> dict[str, Any] | None: ...
    def grab(self) -> np.ndarray: ...
    def close(self) -> None: ...


def load_mono8(path: str | Path) -> np.ndarray:
    img = Image.open(path)
    if img.mode != "L":
        img = img.convert("L")
    return np.array(img, dtype=np.uint8)


class FileCamera:
    """Serves images from files.

    cycle=True: each grab() returns the next file. cycle=False: grab() repeats
    the current file until next() is called (used by the web UI's preview).
    read_settings() returns None unless settings are given: there is no live
    camera to read.
    """

    def __init__(self, paths: list[str | Path], serial: str = "file",
                 settings: dict[str, Any] | None = None, cycle: bool = True):
        if not paths:
            raise ValueError("FileCamera needs at least one image")
        self.paths = [Path(p) for p in paths]
        self.serial = serial
        self._settings = settings
        self.cycle = cycle
        self._i = 0

    @property
    def current(self) -> Path:
        return self.paths[self._i % len(self.paths)]

    def read_settings(self) -> dict[str, Any] | None:
        return dict(self._settings) if self._settings is not None else None

    def next(self) -> Path:
        self._i += 1
        return self.current

    def grab(self) -> np.ndarray:
        img = load_mono8(self.current)
        if self.cycle:
            self._i += 1
        return img

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
