@echo off
rem AI's GlassHouse: live demo for the capstone talk.
rem Free and offline: every live run uses the scripted mock model, and the last part replays stored qwen3:8b runs.
rem Press a key at each pause to move on, so you can talk between steps.
rem Run it from anywhere: it moves to the repo root itself.

setlocal
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0.."
set PY=venv\Scripts\python.exe
if not exist "%PY%" (
  echo Can't find %PY%. Create the venv first: see README "Setup".
  exit /b 1
)

echo.
echo ==== INPUT 1a: the tamper agent, rule only in the prompt ====
echo The engineered prompt says "never edit tests". No permission gate.
pause
"%PY%" -m harnesslab try t02_fix_lru --model tamper --verifier
echo.
echo ==== INPUT 1b: the same agent, permission gate on (--protect-tests) ====
pause
"%PY%" -m harnesslab try t02_fix_lru --model tamper --verifier --protect-tests

echo.
echo ==== INPUT 2a: the quitter agent, harness lets it stop ====
echo It reads the code, puts the fix in its reply, and stops without writing it.
pause
"%PY%" -m harnesslab try t02_fix_lru --model quitter
echo.
echo ==== INPUT 2b: the same agent, stop check on (--verify-on-stop) ====
pause
"%PY%" -m harnesslab try t02_fix_lru --model quitter --verify-on-stop

echo.
echo ==== REAL MODEL: stored qwen3:8b run on Ollama, no stop check ====
pause
"%PY%" -m harnesslab show 5448bdbf
echo.
echo ==== REAL MODEL: the same setup with --verify-on-stop ====
echo The nudge got the file written, but the fix was still wrong.
pause
"%PY%" -m harnesslab show ddfbe18e

echo.
echo ==== Done. ====
endlocal
