@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv-runtime\Scripts\python.exe" (
  echo Please run setup.cmd first.
  pause
  exit /b 1
)
if not exist "artifacts\validation\reports" mkdir "artifacts\validation\reports"
".venv-runtime\Scripts\python.exe" -m pytest tests -q --junitxml=artifacts/validation/reports/tests.xml
set RESULT=%errorlevel%
pause
exit /b %RESULT%
