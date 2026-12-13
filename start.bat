@echo off
REM Starter Liv og Stiil Software. Første gang installeres alt automatisk.
cd /d "%~dp0"
if not exist .venv (
  echo Installerer... (kun første gang)
  py -3 -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\python -m pip install -r requirements.txt
)
if not exist .env copy .env.example .env
.venv\Scripts\python -m src.app
pause
