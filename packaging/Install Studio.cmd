@echo off
setlocal
if not exist "%~dp0runtime\python.exe" (
    echo Embedded Python is missing. Extract the complete offline ZIP for this computer.
    exit /b 2
)
if not "%~1"=="" goto install
set /p "RFE_INSTALL_DIR=Installation folder [%LOCALAPPDATA%\Programs\RFE Analytics Studio]: "
if not defined RFE_INSTALL_DIR set "RFE_INSTALL_DIR=%LOCALAPPDATA%\Programs\RFE Analytics Studio"
"%~dp0runtime\python.exe" -B -m studio.releases install "%~dp0." "%RFE_INSTALL_DIR%"
set "RFE_EXIT=%errorlevel%"
pause
exit /b %RFE_EXIT%
:install
"%~dp0runtime\python.exe" -B -m studio.releases install "%~dp0." %*
exit /b %errorlevel%
