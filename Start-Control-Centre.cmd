@echo off
setlocal
cd /d "%~dp0"
set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if exist "%VENV_PY%" goto run_venv

where py >nul 2>nul
if errorlevel 1 goto no_python

py -3.13 -c "import tkinter" >nul 2>nul
if not errorlevel 1 goto create_venv313

py -3.12 -c "import tkinter" >nul 2>nul
if not errorlevel 1 goto create_venv312

:no_python
echo.
echo Python 3.13 or Python 3.12 with Tkinter could not be found.
echo Install Python from python.org with the Tcl/Tk and IDLE option enabled,
echo then run this launcher again.
pause
goto finish

:create_venv313
py -3.13 -m venv --without-pip ".venv"
if errorlevel 1 goto venv_failed
goto run_venv

:create_venv312
py -3.12 -m venv --without-pip ".venv"
if errorlevel 1 goto venv_failed

:run_venv
"%VENV_PY%" -c "import tkinter" >nul 2>nul
if errorlevel 1 goto venv_failed
"%VENV_PY%" main.py
if errorlevel 1 (
    echo.
    echo Kim Control Centre could not start with the project virtual environment.
    pause
)
goto finish

:venv_failed
echo.
echo The project virtual environment could not be created or does not include Tkinter.
echo Check that Python 3.13 or Python 3.12 with Tcl/Tk is installed, then retry.
pause
goto finish

:finish
endlocal
