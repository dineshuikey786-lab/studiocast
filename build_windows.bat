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
    --collect-all soundcard ^
    --collect-all mediapipe ^
    --collect-all faster_whisper ^
    --collect-all ctranslate2 ^
    --hidden-import pynput.keyboard._win32 ^
    --hidden-import pynput.mouse._win32 ^
    --add-data "studiocast\models;studiocast\models" ^
    run.py
echo.
echo Done. Run dist\StudioCast\StudioCast.exe
