@echo off
rem AI's GlassHouse: start the web app and open it in your browser.
rem Double-click this file, or run it from any folder: it moves to the repo root itself.
rem First run: it makes the venv and installs requirements.txt (needs Python 3.11+ on PATH).
rem Stop the app with Ctrl+C in this window.

setlocal
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"

set PORT=8000
if not "%~1"=="" set PORT=%~1
set PY=venv\Scripts\python.exe

if not exist "%PY%" (
  echo No venv yet. Creating it and installing requirements, this takes a minute...
  python -m venv venv || (
    echo Could not run "python". Install Python 3.11 or newer and tick "Add to PATH".
    pause
    exit /b 1
  )
  "%PY%" -m pip install -q -r requirements.txt || (
    echo pip install failed. See the error above.
    pause
    exit /b 1
  )
)

if not exist ".env" (
  echo.
  echo Note: no .env file. Mock models work without one.
  echo For Gemini, copy .env.example to .env and set GOOGLE_API_KEY.
  echo.
)

rem Open the browser a few seconds from now, once the server is listening.
start "" /min cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1:%PORT%"

echo Starting AI's GlassHouse on http://127.0.0.1:%PORT%  (Ctrl+C to stop)
"%PY%" -m harnesslab serve --port %PORT%
if errorlevel 1 (
  echo.
  echo The server stopped with an error. If the port is busy, try: start_app.bat 8001
  pause
)
endlocal
