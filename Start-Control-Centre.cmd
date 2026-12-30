@echo off
setlocal
cd /d "%~dp0"
py -3.12 main.py
if errorlevel 1 (
    echo.
    echo Kim Control Centre did not start. Check that Python 3.12 is installed.
    pause
)
endlocal
