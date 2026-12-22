@echo off
title Tele-MER
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -r backend\requirements.txt
)
if not "%1"=="quiet" start "" http://localhost:8771
:run
.venv\Scripts\python.exe backend\server.py
if %errorlevel%==4 goto end
ping -n 3 127.0.0.1 >nul
goto run
:end
if not "%1"=="quiet" pause
