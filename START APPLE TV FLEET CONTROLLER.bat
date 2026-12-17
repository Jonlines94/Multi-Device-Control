@echo off
setlocal
title STREAMING DEVICE FLEET CONTROLLER
cd /d "%~dp0"

rem First run: create the environment automatically.
if not exist ".venv\Scripts\python.exe" (
  echo First run - setting up the environment. This takes a minute...
  call setup.bat
  if errorlevel 1 (
    echo.
    echo SETUP FAILED. See the messages above.
    pause
    exit /b 1
  )
)

".venv\Scripts\python.exe" -m app.launcher %*
if errorlevel 1 (
  echo.
  echo Streaming Device Fleet Controller stopped with an error.
  pause
  exit /b 1
)
endlocal
