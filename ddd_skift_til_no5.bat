@echo off
chcp 65001 >nul
REM Flytter robotten til no5.dddbackoffice.com (maskinen "Claude"). Skridt 1: du logger selv ind. Skridt 2: test.
REM Robotten skifter foerst adresse, naar testen er lykkedes. Indtil da bruger den den gamle adresse.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (echo Koer start.bat foerst. & pause & exit /b 1)
".venv\Scripts\python" -m src.butiksdata.robot opsaet no5
".venv\Scripts\python" -m src.butiksdata.robot test no5
if errorlevel 1 (echo. & echo Der skete en fejl. Tryk en tast for at lukke vinduet. & pause >nul) else (echo. & echo Faerdig. Vinduet lukker om 10 sekunder. & timeout /t 10 >nul)
