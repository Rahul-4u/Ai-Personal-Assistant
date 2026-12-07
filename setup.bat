@echo off
echo ============================================
echo   JARVIS // Personal AI Agent Setup
echo ============================================

if not exist venv (
    echo [1/3] Creating Python virtual environment...
    python -m venv venv
)

echo [2/3] Installing dependencies...
call venv\Scripts\activate.bat
python -m pip install --upgrade pip
pip install -r requirements.txt

if not exist .env (
    echo [3/3] Creating .env from .env.example...
    copy .env.example .env >nul
    echo IMPORTANT: Open .env and add your GEMINI_API_KEY!
) else (
    echo [3/3] .env already exists. Skipping copy.
)

echo.
echo Setup complete! Run start_jarvis.bat to launch Jarvis.
pause
