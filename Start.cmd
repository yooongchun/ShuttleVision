@echo off
setlocal
cd /d "%~dp0"
set "PY=%LOCALAPPDATA%\Python\bin\python3.exe"
if not exist "%PY%" set "PY=python3"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -I server.py
if errorlevel 1 pause
