"""Whether the first-run setup has been finished (or dismissed), kept in /data/setup.json."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

log = logging.getLogger("vproc.setup_state")


class SetupState:
    def __init__(self, path: Path):
        self.path = path
        self.done = self._load()

    def set_done(self, done: bool) -> None:
        self.done = done
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"done": done}, indent=2))
        os.replace(tmp, self.path)

    def _load(self) -> bool:
        try:
            return bool(json.loads(self.path.read_text()).get("done", False))
        except FileNotFoundError:
            return False
        except (OSError, ValueError, AttributeError) as exc:
            log.error("could not read %s (%s); the setup will be offered again", self.path, exc)
            return False
