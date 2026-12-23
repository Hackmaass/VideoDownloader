@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment...
    python -m venv .venv
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

echo Starting Mass Video Downloader on http://127.0.0.1:8000 ...
".venv\Scripts\python.exe" -m app
