@echo off
REM One-click launcher: creates a virtual environment on first run, then starts StudioCast.
cd /d "%~dp0"
if not exist .venv (
    echo Setting up StudioCast for the first time...
    py -3 -m venv .venv || python -m venv .venv
    call .venv\Scripts\activate.bat
    python -m pip install --upgrade pip
    pip install -r requirements.txt
) else (
    call .venv\Scripts\activate.bat
)
python run.py
