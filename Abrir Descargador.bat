@echo off
cd /d "%~dp0"
title Descargador YouTube
python -c "import flask, yt_dlp" >nul 2>&1 || python -m pip install -r requirements.txt
python app.py
pause
