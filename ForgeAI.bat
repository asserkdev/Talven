@echo off
setlocal EnableDelayedExpansion

REM ForgeAI Desktop Launcher
REM Resolves paths relative to this batch file's location.

set "FORGE_ROOT=%~dp0"
if "%FORGE_ROOT:~-1%" == "\" set "FORGE_ROOT=%FORGE_ROOT:~0,-1%"

set "LAUNCH_SCRIPT=%FORGE_ROOT%\launch_forgeai_gui.pyw"

REM Prefer pythonw.exe (no terminal window) over python.exe.
for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\pythonw.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
    "%LOCALAPPDATA%\Programs\Python\Python310\pythonw.exe"
    "pythonw.exe"
    "python.exe"
) do (
    if exist %%P (
        set "PYTHON_EXE=%%~P"
        goto :found_python
    )
)

REM Fallback: try pythonw from PATH.
where pythonw >nul 2>&1
if %ERRORLEVEL% == 0 (
    set "PYTHON_EXE=pythonw"
    goto :found_python
)

where python >nul 2>&1
if %ERRORLEVEL% == 0 (
    set "PYTHON_EXE=python"
    goto :found_python
)

REM No Python found — show error.
echo ForgeAI could not find a Python installation.
echo Please install Python 3.10 or later and try again.
pause
exit /b 1

:found_python
cd /d "%FORGE_ROOT%"

REM Launch using pythonw (no console window) with the .pyw entry point.
start "" /B "%PYTHON_EXE%" "%LAUNCH_SCRIPT%"
exit /b 0
