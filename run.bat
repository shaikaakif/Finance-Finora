@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Finora is not set up yet. Run setup.bat first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" main.py
if errorlevel 1 (
    echo.
    echo Finora stopped with an error. Check data\logs\finora.log
    pause
)
