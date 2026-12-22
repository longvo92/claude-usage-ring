"""Entry point: one widget per Windows session."""
from __future__ import annotations

import sys


def main() -> int:
    if sys.platform != "win32":
        print("claude-usage-ring only runs on Windows.", file=sys.stderr)
        return 1
    from PySide6.QtWidgets import QApplication

    from . import win
    from .codex import CodexSource
    from .history import History
    from .settings import Settings
    from .usage import UsageSource
    from .widget import UsageRing

    if not win.claim_single_instance():
        return 0
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)  # the widget hides itself behind fullscreen apps
    source = UsageSource(History())
    source.start()
    codex = CodexSource()
    codex.start()
    widget = UsageRing(source, Settings.load(), codex)
    code = app.exec()
    del widget
    return code


if __name__ == "__main__":
    sys.exit(main())
