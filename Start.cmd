@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -I -X utf8 launch.py %*
) else if exist "runtime\python.exe" (
  "runtime\python.exe" -I -X utf8 launch.py %*
) else if defined SHUTTLE_PYTHON (
  "%SHUTTLE_PYTHON%" -I -X utf8 launch.py %*
) else if exist "%LOCALAPPDATA%\Python\bin\python3.exe" (
  "%LOCALAPPDATA%\Python\bin\python3.exe" -I -X utf8 launch.py %*
) else (
  where py >nul 2>nul
  if not errorlevel 1 (
    py -3 -I -X utf8 launch.py %*
  ) else (
    python -I -X utf8 launch.py %*
  )
)
set "RC=%ERRORLEVEL%"
popd
if not "%RC%"=="0" if "%~1"=="" pause
exit /b %RC%
