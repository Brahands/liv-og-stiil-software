@echo off
chcp 65001 >nul
REM Bestiller gaarsdagens finansrapport i DDD med synligt Chrome-vindue og gemmer den.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (echo Koer start.bat foerst. & pause & exit /b 1)
".venv\Scripts\python" -m src.butiksdata.robot test %*
if errorlevel 1 (echo. & echo Der skete en fejl. Tryk en tast for at lukke vinduet. & pause >nul) else (echo. & echo Faerdig. Vinduet lukker om 10 sekunder. & timeout /t 10 >nul)
