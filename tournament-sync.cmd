@echo off
setlocal
cd /d "%~dp0"
set "SYNC_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%SYNC_PYTHON%" (
    echo Create the .venv and install browser dependencies using the Windows steps in README.md.
    pause
    exit /b 1
)

choice /C SHL /N /M "[S] Sync current year   [H] Scan a historical year   [L] Sign in: "
if errorlevel 4 exit /b 1
if errorlevel 3 goto login
if errorlevel 2 goto historical
if errorlevel 1 goto sync
exit /b 1

:historical
"%SYNC_PYTHON%" -X utf8 "%~dp0tournament_browser.py" --review --prompt-year
goto finish

:sync
"%SYNC_PYTHON%" -X utf8 "%~dp0tournament_browser.py" --review
goto finish

:login
"%SYNC_PYTHON%" -X utf8 "%~dp0tournament_browser.py" --login

:finish
set "SYNC_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %SYNC_EXIT%
