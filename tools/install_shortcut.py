import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]

SCRIPT = r'''
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding
$root = $env:SONGSCOPE_INSTALL_ROOT
$launcher = Join-Path $root 'launch.vbs'
$icon = Join-Path $root 'static\songscope.ico'
if (-not (Test-Path -LiteralPath $launcher) -or -not (Test-Path -LiteralPath $icon)) {
    throw 'SongScope launcher or icon is missing.'
}
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
if (-not (Test-Path -LiteralPath $desktop -PathType Container)) {
    throw 'The Windows Desktop folder is unavailable.'
}
$path = Join-Path $desktop 'SongScope.lnk'
$shell = New-Object -ComObject WScript.Shell
$shortcut = $shell.CreateShortcut($path)
$description = 'SongScope local music workspace'
if ((Test-Path -LiteralPath $path) -and $shortcut.Description -ne $description) {
    throw 'A different SongScope shortcut already exists. It was not replaced.'
}
$shortcut.TargetPath = Join-Path $env:SystemRoot 'System32\wscript.exe'
$shortcut.Arguments = '"' + $launcher + '"'
$shortcut.WorkingDirectory = $root
$shortcut.IconLocation = $icon + ',0'
$shortcut.WindowStyle = 7
$shortcut.Description = $description
$shortcut.Save()
[pscustomobject]@{ shortcut = $path; launcher = $launcher; window = 'minimized' } | ConvertTo-Json -Compress
'''


def main():
    if os.name != "nt":
        print("Desktop shortcut installation is available on Windows only.")
        return 1
    environment = {**os.environ, "SONGSCOPE_INSTALL_ROOT": str(ROOT)}
    try:
        result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", SCRIPT], env=environment,
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        print("Cannot create the shortcut. Check whether Windows PowerShell is available.")
        return 1
    if result.returncode:
        print(result.stderr.strip() or "Shortcut creation failed.")
        return 1
    print(result.stdout.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
