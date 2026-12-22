@echo off
chcp 65001 >nul
REM Aabner robottens Chrome, saa du selv kan logge ind i DDD-portalen. Robotten kender aldrig din kode.
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (echo Koer start.bat foerst. & pause & exit /b 1)
".venv\Scripts\python" -m src.butiksdata.robot opsaet %*
pause
