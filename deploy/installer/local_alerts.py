"""OS adapters for the local centre. No user-controlled text leaves the ledger."""

import os
import subprocess
import sys
import threading
from pathlib import Path

from local_stack import HIDDEN, write_private

MESSAGES = {
    "delivery_delayed": "Доставка задерживается. Откройте панель для проверки.",
    "delivery_recovered": "Доставка подтверждена. Подробности в панели.",
    "test": "Проверка уведомлений о доставке.",
}

WINDOWS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
$script:shown = $false
$icon = New-Object System.Windows.Forms.NotifyIcon
try {
    $icon.Icon = [Drawing.SystemIcons]::Information
    $icon.Visible = $true
    $icon.add_BalloonTipShown({ $script:shown = $true })
    $icon.ShowBalloonTip(4000, 'Syncthing Control Center', 'MESSAGE',
                         [System.Windows.Forms.ToolTipIcon]::Info)
    $timer = [Diagnostics.Stopwatch]::StartNew()
    while ($timer.ElapsedMilliseconds -lt 5000) {
        [System.Windows.Forms.Application]::DoEvents()
        Start-Sleep -Milliseconds 50
    }
} finally {
    $icon.Dispose()
}
if (-not $script:shown) { exit 1 }
"""


def notify(kind):
    message = MESSAGES.get(kind)
    if not message:
        return False
    if sys.platform == "win32":
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        args = [
            str(shell),
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-STA",
            "-Command",
            WINDOWS.replace("MESSAGE", message),
        ]
    elif sys.platform == "darwin":
        script = f'display notification "{message}" with title "Syncthing Control Center"'
        args = ["/usr/bin/osascript", "-e", script]
    else:
        return False
    result = subprocess.run(
        args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=12,
        creationflags=HIDDEN,
    )
    # AppleScript can exit successfully even if Notification Centre suppressed it.
    return sys.platform == "win32" and result.returncode == 0


class LocalAlerts:
    def __init__(self, state, home):
        from app.analytics.alerts.local import DesktopChannel
        from app.analytics.alerts.observer import observe

        self.stop = threading.Event()
        if sys.platform in ("win32", "darwin"):
            state.desktop_alerts = DesktopChannel(
                home / "desktop-alerts.json", write_private, notify
            )
        self.thread = threading.Thread(
            target=observe, args=(state, self.stop), name="local-delivery-alerts"
        )
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join()
