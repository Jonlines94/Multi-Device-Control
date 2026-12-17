@echo off
rem Google TV IME engineering test: androidtvremote2 used directly with the stored pairing credential.
rem Usage: imetest.bat 10.48.52.40            (listen 15 s, then send GOOGLE TV TEST)
rem        imetest.bat 10.48.52.40 --no-send  (listen only)
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Virtual environment missing. Run setup.bat first.
  exit /b 1
)
.venv\Scripts\python.exe tools\ime_direct_test.py %*
