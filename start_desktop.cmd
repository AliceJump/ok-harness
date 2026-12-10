@echo off
setlocal
title ok-harness Desktop App
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src"
if exist "%~dp0start.local.cmd" call "%~dp0start.local.cmd"
if not defined OK_PY if exist "%~dp0.venv\Scripts\python.exe" set "OK_PY=%~dp0.venv\Scripts\python.exe"
if not defined OK_PY for /f "delims=" %%P in ('where python.exe 2^>nul') do if not defined OK_PY set "OK_PY=%%P"
if not defined OK_PY (
  echo Python 3.11+ is required. Set OK_PY or create .venv.
  pause
  exit /b 1
)
"%OK_PY%" -X utf8 -m ok_harness web --desktop
if errorlevel 1 pause
