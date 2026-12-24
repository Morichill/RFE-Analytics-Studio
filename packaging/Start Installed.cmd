@echo off
setlocal
if not exist "%~dp0launcher\python.exe" (
    echo Studio launcher is missing. Run the offline setup again.
    exit /b 2
)
"%~dp0launcher\python.exe" -B "%~dp0Start Installed.pyw" %*
exit /b %errorlevel%
