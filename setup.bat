@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    python -m venv .venv || goto :error
)

echo Installing Finora dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip --quiet || goto :error
".venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet || goto :error

".venv\Scripts\python.exe" main.py --init || goto :error

echo.
echo Setup complete.
echo Next: open .env, add TELEGRAM_BOT_TOKEN, TELEGRAM_ALLOWED_USER_IDS and DEEPSEEK_API_KEY.
echo Then run: .venv\Scripts\python.exe main.py --check
echo Start Finora with: run.bat
pause
exit /b 0

:error
echo.
echo Setup failed. Review the message above.
pause
exit /b 1
