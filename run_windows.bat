@echo off
REM One-click launcher for the source version: installs Python 3.11 if needed (via winget),
REM creates a virtual environment on first run, then starts StudioCast.
REM Tip: the portable build (StudioCast-Windows-x64.zip) needs none of this - just run StudioCast.exe.
cd /d "%~dp0"
if exist .venv\Scripts\python.exe goto run

set "PY="
where py >nul 2>nul && (py -3.11 -c "import sys" >nul 2>nul && set "PY=py -3.11")
if not defined PY where py >nul 2>nul && (py -3 -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>nul && set "PY=py -3")
if not defined PY where python >nul 2>nul && (python -c "import sys; sys.exit(sys.version_info < (3,10))" >nul 2>nul && set "PY=python")
if not defined PY (
    echo Python 3.10+ was not found. Installing Python 3.11 with winget...
    winget install -e --id Python.Python.3.11 --scope user --accept-package-agreements --accept-source-agreements
    if errorlevel 1 (
        echo Could not install Python automatically. Install Python 3.11 from https://www.python.org and run this again.
        pause
        exit /b 1
    )
    set "PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
)

echo Setting up StudioCast for the first time (a few minutes)...
%PY% -m venv .venv || (echo Could not create the virtual environment. & pause & exit /b 1)
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\python.exe -m pip install -r requirements.txt || (echo Installing packages failed. & pause & exit /b 1)

:run
start "" .venv\Scripts\pythonw.exe run.py
