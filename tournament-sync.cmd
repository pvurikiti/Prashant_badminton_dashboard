@echo off
setlocal
cd /d "%~dp0"
set "SYNC_PYTHON=%~dp0.venv\Scripts\python.exe"
if not exist "%SYNC_PYTHON%" (
    echo Create the .venv and install browser dependencies using the Windows steps in README.md.
    pause
    exit /b 1
)

choice /C LP /N /M "[L] Sign in   [P] Preview this year's tournament results: "
if errorlevel 3 exit /b 1
if errorlevel 2 (
    "%SYNC_PYTHON%" -X utf8 "%~dp0tournament_browser.py" --dry-run
) else if errorlevel 1 (
    "%SYNC_PYTHON%" -X utf8 "%~dp0tournament_browser.py" --login
) else (
    exit /b 1
)
set "SYNC_EXIT=%ERRORLEVEL%"
echo.
pause
exit /b %SYNC_EXIT%
