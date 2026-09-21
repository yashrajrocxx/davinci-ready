"""KDE notifications. notify-send first, kdialog fallback. Never raises."""
from __future__ import annotations

import shutil
import subprocess


def notify(title: str, body: str, *, urgency: str = "normal") -> None:
    title, body = str(title), str(body)
    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "--app-name", "Resolve Media",
                 "-u", urgency, title, body],
                capture_output=True, timeout=10,
            )
            return
        except OSError:
            pass
    if shutil.which("kdialog"):
        try:
            subprocess.run(
                ["kdialog", "--passivepopup", f"{title}\n{body}", "10"],
                capture_output=True, timeout=10,
            )
            return
        except OSError:
            pass
    print(f"[{title}] {body}")
