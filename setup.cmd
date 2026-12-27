@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
where uv >nul 2>nul
if errorlevel 1 goto with_python
if not exist ".venv-runtime\Scripts\python.exe" (
  uv venv --python 3.10 .venv-runtime
  if errorlevel 1 goto failed
)
uv pip install --python .venv-runtime\Scripts\python.exe -r requirements.txt
if errorlevel 1 goto failed
uv pip check --python .venv-runtime\Scripts\python.exe
if errorlevel 1 goto failed
goto success
:with_python
if not exist ".venv-runtime\Scripts\python.exe" (
  py -3.10 -m venv .venv-runtime
  if errorlevel 1 goto failed
)
".venv-runtime\Scripts\python.exe" -m ensurepip
if errorlevel 1 goto failed
".venv-runtime\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
".venv-runtime\Scripts\python.exe" -m pip check
if errorlevel 1 goto failed
:success
echo Dependencies are ready. Run start.cmd to open SongScope.
pause
exit /b 0
:failed
echo Setup failed. Check network access and Python 3.10 or uv installation.
pause
exit /b 1
