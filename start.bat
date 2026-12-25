@echo off
rem Starts Quran Clips, Clip Factory and the Cut Editor, then opens the browser.
cd /d "%~dp0"
title YT Clip Editor
if not exist "venv\Scripts\python.exe" (
  echo The Python environment is missing. Run these two commands in this folder, then try again:
  echo   py -m venv venv
  echo   venv\Scripts\python -m pip install -r requirements.txt
  pause
  exit /b 1
)
"venv\Scripts\python.exe" tools\launcher.py %*
if errorlevel 1 pause
