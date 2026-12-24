@echo off
call "%~dp0Start Studio.cmd" --demo %*
exit /b %errorlevel%
