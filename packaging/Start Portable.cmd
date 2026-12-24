@echo off
setlocal
set "STUDIO_PORTABLE=1"
if not defined STUDIO_DATA set "STUDIO_DATA=%~dp0Data"
"%~dp0runtime\python.exe" -B -m studio %*
exit /b %errorlevel%
