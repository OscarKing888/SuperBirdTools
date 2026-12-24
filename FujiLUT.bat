@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" -m fuji_lut %*
exit /b %errorlevel%
