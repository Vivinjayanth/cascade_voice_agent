@echo off
title Tele-MER Pipecat
cd /d "%~dp0"
if not exist .venv-pipecat\Scripts\python.exe (
  python -m venv .venv-pipecat
  .venv-pipecat\Scripts\python.exe -m pip install -r backend\requirements-pipecat.txt
)
if not "%1"=="quiet" start "" http://localhost:8772
:run
.venv-pipecat\Scripts\python.exe backend\agent.py
if %errorlevel%==4 goto end
ping -n 3 127.0.0.1 >nul
goto run
:end
if not "%1"=="quiet" pause
