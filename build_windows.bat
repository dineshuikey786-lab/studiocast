@echo off
REM Builds a standalone StudioCast.exe (no Python needed on the target PC) into dist\StudioCast\
cd /d "%~dp0"
if not exist .venv (
    py -3 -m venv .venv || python -m venv .venv
)
call .venv\Scripts\activate.bat
pip install -r requirements.txt pyinstaller
pyinstaller --noconfirm --windowed --name StudioCast ^
    --collect-all imageio_ffmpeg ^
    --collect-all _sounddevice_data ^
    --collect-all _soundfile_data ^
    run.py
echo.
echo Done. Run dist\StudioCast\StudioCast.exe
