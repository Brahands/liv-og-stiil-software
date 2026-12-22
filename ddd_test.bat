@echo off
chcp 65001 >nul
REM Bestiller gaarsdagens finansrapport i DDD med synligt Chrome-vindue og gemmer den.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (echo Koer start.bat foerst. & pause & exit /b 1)
".venv\Scripts\python" -m src.butiksdata.robot test %*
pause
