@echo off
chcp 65001 >nul
REM Holder Liv og Stiil Software koerende i baggrunden.
REM Startes skjult af autostart_skjult.vbs (genvej i Windows' Startup-mappe).
REM Hvis appen stopper, startes den igen efter 15 sekunder.
cd /d "%~dp0"
if not exist "data" mkdir "data"
:loop
netstat -ano | findstr /R /C:":8870 .*LISTENING" >nul
if errorlevel 1 (
  fc /b "requirements.txt" ".venv\requirements.installed" >nul 2>&1 || (
    ".venv\Scripts\python" -m pip install -r requirements.txt >> "data\app.log" 2>&1 && copy /y "requirements.txt" ".venv\requirements.installed" >nul
  )
  echo %date% %time% Starter appen >> "data\app.log"
  ".venv\Scripts\python" -m src.app >> "data\app.log" 2>&1
  echo %date% %time% Appen stoppede >> "data\app.log"
)
timeout /t 15 /nobreak >nul
goto loop
