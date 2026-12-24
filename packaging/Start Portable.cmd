@echo off
setlocal
if not exist "%~dp0runtime\python.exe" (
    echo Embedded Python is missing. Extract the complete offline ZIP for this computer.
    if "%~1"=="" pause
    exit /b 2
)
"%~dp0runtime\python.exe" -B "%~dp0Run Portable.py" %*
set "RFE_EXIT=%errorlevel%"
if not "%RFE_EXIT%"=="0" if "%~1"=="" pause
exit /b %RFE_EXIT%
