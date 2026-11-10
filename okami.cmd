@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m okami_ssh %*
exit /b %errorlevel%
