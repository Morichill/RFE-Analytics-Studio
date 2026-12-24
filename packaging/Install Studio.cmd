@echo off
setlocal
if "%~1"=="" (
    echo Usage: Install Studio.cmd ^<installation-folder^>
    exit /b 2
)
"%~dp0runtime\python.exe" -B -m studio.releases install "%~dp0." %*
exit /b %errorlevel%
