"""User settings: what each of Claude and Codex shows, background, position and dragging."""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

TRANSPARENT, BLACK = BACKGROUNDS = ("transparent", "black")
USED, LEFT = VIEWS = ("used", "left")  # what a ring shows: how much is used, or how much is left
WINDOWS = ("5h", "Week")               # the limits a user can switch off one by one


def settings_path() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home()) / "claude-usage-ring" / "settings.json"


def _view(value: object) -> str:
    return value if value in VIEWS else USED


def _windows(value: object) -> list[str]:
    """The known windows in the list, in their usual order; all of them when nothing valid is left."""
    chosen = [name for name in WINDOWS if isinstance(value, list) and name in value]
    return chosen or list(WINDOWS)


@dataclass
class Settings:
    background: str = TRANSPARENT
    draggable: bool = False
    show_claude: bool = True
    show_codex: bool = True  # still hidden while Codex is not installed
    claude_view: str = USED
    codex_view: str = USED
    claude_windows: list[str] = field(default_factory=lambda: list(WINDOWS))
    codex_windows: list[str] = field(default_factory=lambda: list(WINDOWS))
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
                       show_codex=data.get("show_codex") is not False,
                       claude_view=_view(data.get("claude_view")), codex_view=_view(data.get("codex_view")),
                       claude_windows=_windows(data.get("claude_windows")),
                       codex_windows=_windows(data.get("codex_windows")), x=x, y=y)
        except (OSError, ValueError, AttributeError):
            return cls()

    def save(self) -> None:
        path = settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
