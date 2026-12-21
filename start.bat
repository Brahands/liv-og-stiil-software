@echo off
chcp 65001 >nul
REM Starter Liv og Stiil Software. Foerste gang installeres alt automatisk.
cd /d "%~dp0"
if not exist "requirements.txt" (
  echo.
  echo FEJL: Filerne er ikke pakket ud.
  echo Hoejreklik paa zip-filen, vaelg "Udpak alle" til C:\Udvikling\liv-og-stiil-software
  echo og dobbeltklik start.bat i den udpakkede mappe.
  echo.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo Installerer, kun foerste gang...
  py -3 -m venv .venv 2>nul || python -m venv .venv
  ".venv\Scripts\python" -m pip install --upgrade pip
  ".venv\Scripts\python" -m pip install -r requirements.txt || (echo Installationen fejlede. & pause & exit /b 1)
)
REM Installer nye pakker, hvis requirements.txt er aendret siden sidst
fc /b "requirements.txt" ".venv\requirements.installed" >nul 2>&1 || (
  echo Opdaterer pakker...
  ".venv\Scripts\python" -m pip install -r requirements.txt || (echo Installationen fejlede. & pause & exit /b 1)
  copy /y "requirements.txt" ".venv\requirements.installed" >nul
)
if not exist ".env" copy ".env.example" ".env" >nul
findstr /b /c:"MILJOE=test" .env >nul && (title Liv og Stiil TEST & echo TESTMILJOE: appen koerer paa http://localhost:8871) || (title Liv og Stiil & echo Appen koerer paa http://localhost:8870)
echo Luk vinduet for at stoppe appen.
".venv\Scripts\python" -m src.app
pause
