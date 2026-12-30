@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 goto no_python

py -3.13 -c "import tkinter" >nul 2>nul
if not errorlevel 1 goto run_python313

py -3.12 -c "import tkinter" >nul 2>nul
if not errorlevel 1 goto run_python312

:no_python
echo.
echo Python 3.13 or Python 3.12 with Tkinter could not be found.
echo Install Python from python.org with the Tcl/Tk and IDLE option enabled,
echo then run this launcher again.
pause
goto finish

:run_python313
py -3.13 main.py
if errorlevel 1 (
    echo.
    echo Kim Control Centre could not start with Python 3.13.
    pause
)
goto finish

:run_python312
py -3.12 main.py
if errorlevel 1 (
    echo.
    echo Kim Control Centre could not start with Python 3.12.
    pause
)

:finish
endlocal
