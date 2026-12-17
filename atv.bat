@echo off
rem Helper: runs the bench-test utility inside the virtual environment.
rem Usage: atv.bat discover | atv.bat pair 10.48.x.x | ...
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Virtual environment missing. Run setup.bat first.
  exit /b 1
)
.venv\Scripts\python.exe tools\atv_test.py %*
