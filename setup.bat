@echo off
setlocal
cd /d "%~dp0"
echo === Streaming Device Fleet Controller - setup (developer / source install) ===

where python >nul 2>nul
if errorlevel 1 (
  echo Python 3 was not found on PATH. Install Python 3.10+ from python.org ^(tick "Add to PATH"^) and re-run.
  exit /b 1
)

if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv || exit /b 1
)

call .venv\Scripts\activate.bat || exit /b 1
python -m pip install --upgrade pip || exit /b 1

rem pyatv is pinned exactly in requirements.txt; requirements-lock.txt pins its dependencies.
pip install -r requirements.txt -c requirements-lock.txt || exit /b 1

if not exist data mkdir data
if not exist logs mkdir logs

rem The database is created automatically on first start.
echo.
echo Setup complete. Verify the environment:
echo   atv.bat version
endlocal
