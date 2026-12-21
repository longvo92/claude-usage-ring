"""User settings: which usage rings to show, background, position and whether the widget can be dragged."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

TRANSPARENT, BLACK = BACKGROUNDS = ("transparent", "black")


def settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home()) / "claude-usage-ring" / "settings.json"


@dataclass
class Settings:
    background: str = TRANSPARENT
    draggable: bool = False
    show_claude: bool = True
    show_codex: bool = True  # still hidden while Codex is not installed
    x: int | None = None    # None for both: docked at the left end of the taskbar
    y: int | None = None

    @classmethod
    def load(cls) -> Settings:
        """Defaults when the file is missing or damaged: a bad file must not stop the widget."""
        try:
            data = json.loads(settings_path().read_text(encoding="utf-8"))
            x, y = data.get("x"), data.get("y")
            if type(x) is not int or type(y) is not int:
                x = y = None
            background = data.get("background")
            if background not in BACKGROUNDS:
                background = TRANSPARENT
            return cls(background=background, draggable=data.get("draggable") is True,
                       show_claude=data.get("show_claude") is not False,
                       show_codex=data.get("show_codex") is not False, x=x, y=y)
        except (OSError, ValueError, AttributeError):
            return cls()

    def save(self) -> None:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
