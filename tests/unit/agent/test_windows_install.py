import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


if sys.platform == "win32":

    def test_windows_installer_parses_in_native_powershell():
        code = """
    $tokens = $null
    $errors = $null
    $path = Join-Path (Get-Location) 'deploy/agent/windows.ps1'
    [System.Management.Automation.Language.Parser]::ParseFile(
        $path, [ref] $tokens, [ref] $errors
    ) | Out-Null
    if ($errors.Count -gt 0) { $errors | Out-String | Write-Output; exit 1 }
    Get-Command New-ScheduledTaskSettingsSet, Register-ScheduledTask -ErrorAction Stop | Out-Null
    """
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", code],
            cwd=ROOT,
            capture_output=True,
            timeout=30,
            text=True,
        )
        assert result.returncode == 0, result.stdout + result.stderr
