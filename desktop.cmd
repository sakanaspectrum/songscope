@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv-runtime\Scripts\python.exe" (
  echo Python environment is missing. Run setup.cmd first.
  pause
  exit /b 1
)
".venv-runtime\Scripts\python.exe" tools\install_shortcut.py
set RESULT=%errorlevel%
if "%RESULT%"=="0" echo Double-click SongScope on your Desktop to start.
pause
exit /b %RESULT%
