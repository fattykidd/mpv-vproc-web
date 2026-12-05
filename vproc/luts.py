"""Display calibration 3D LUTs, uploaded from the web page and kept in /data/luts.

A preset's "Display 3D LUT" setting names one of these files; mpv applies it as the very
last step (--target-lut), to the picture already encoded for the display's primaries and
transfer. So a LUT must be made for the same primaries and gamma as the preset's Display
settings: typically a calibration LUT from a meter and calibration software.

Only the Adobe/Resolve .cube 3D format is taken, and a file is checked before it's kept,
so a bad upload can't stop mpv from starting.
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path

log = logging.getLogger("vproc.luts")

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()-]{0,78}\.cube")
MAX_BYTES = 64 * 1024 * 1024  # a 65-point LUT is about 8 MB as text
SIZES = range(2, 257)


def check_name(name: str) -> None:
    if not NAME.fullmatch(name):
        raise ValueError("a LUT file name must end in .cube and use only letters, digits, spaces and . _ ( ) -")


def check_cube(data: bytes) -> int:
    """Checks a .cube file holds a complete 3D LUT; returns its size (points per side)."""
    if len(data) > MAX_BYTES:
        raise ValueError(f"the LUT is larger than {MAX_BYTES // (1024 * 1024)} MB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    size = None
    rows = 0
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        keyword = parts[0]
        if keyword == "LUT_3D_SIZE":
            size = int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else None
            if size not in SIZES:
                raise ValueError("LUT_3D_SIZE must be between 2 and 256")
        elif keyword == "LUT_1D_SIZE":
            raise ValueError("this is a 1D LUT; a 3D LUT (LUT_3D_SIZE) is needed")
        elif keyword[0].isdigit() or keyword[0] in "-.":
            try:
                [float(p) for p in parts]
            except ValueError:
                raise ValueError(f"not a number in the LUT data: {line[:40]!r}") from None
            if len(parts) != 3:
                raise ValueError(f"each LUT entry needs three values: {line[:40]!r}")
            rows += 1
    if size is None:
        raise ValueError("not a 3D .cube LUT: LUT_3D_SIZE is missing")
    if rows != size**3:
        raise ValueError(f"the LUT has {rows} entries; a size-{size} LUT needs {size**3}")
    return size


class LutStore:
    def __init__(self, directory: Path):
        self.directory = directory

    def names(self) -> list[str]:
        if not self.directory.is_dir():
            return []
        return sorted(p.name for p in self.directory.iterdir() if p.is_file() and NAME.fullmatch(p.name))

    def path(self, name: str) -> Path | None:
        """The file for a LUT name, if it's there."""
        if not NAME.fullmatch(name):
            return None
        path = self.directory / name
        return path if path.is_file() else None

    def save(self, name: str, data: bytes) -> int:
        """Checks and keeps a LUT, replacing one of the same name; returns its size."""
        check_name(name)
        size = check_cube(data)
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = self.directory / f".{name}.tmp"
        tmp.write_bytes(data)
        os.replace(tmp, self.directory / name)
        log.info("saved 3D LUT %s (%d points per side)", name, size)
        return size

    def delete(self, name: str) -> None:
        path = self.path(name)
        if path is None:
            raise KeyError(name)
        path.unlink()
        log.info("deleted 3D LUT %s", name)
