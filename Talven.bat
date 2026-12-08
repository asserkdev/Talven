@echo off
setlocal
set "TALVEN_ROOT=%~dp0"
set "LAUNCH_SCRIPT=%TALVEN_ROOT%launch_talven_gui.pyw"

where py >nul 2>nul
if not errorlevel 1 (
    py -3 "%LAUNCH_SCRIPT%"
    exit /b %errorlevel%
)

where pythonw >nul 2>nul
if not errorlevel 1 (
    pythonw "%LAUNCH_SCRIPT%"
    exit /b %errorlevel%
)

echo Talven could not find a Python installation.
pause
