@echo off
setlocal
title SongScope - Local Service
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist ".venv-runtime\Scripts\python.exe" (
  echo Python environment is missing. Run setup.cmd first.
  if /i "%~1"=="hidden" exit /b 1
  pause
  exit /b 1
)
".venv-runtime\Scripts\python.exe" start.py
if errorlevel 1 (
  if /i "%~1"=="hidden" exit /b 1
  pause
)
