@echo off
setlocal
cd /d "%~dp0"
if not exist ".studio-env\Scripts\python.exe" goto create
".studio-env\Scripts\python.exe" -c "from PySide6 import QtCore; import importlib.util, openpyxl, pyqtgraph, serial, sysconfig, pyvisa_py; importlib.import_module('duckdb' if sysconfig.get_platform() == 'win-arm64' else 'pyarrow'); raise SystemExit(any(importlib.util.find_spec(m) is None for m in ('ase','periodictable','scipy')))" >nul 2>nul
if errorlevel 1 goto install
goto launch

:create
where uv >nul 2>nul
if errorlevel 1 (
    py -3.12 -m venv .studio-env || goto failed
) else (
    uv venv --python 3.12 .studio-env || goto failed
)

:install
where uv >nul 2>nul
if errorlevel 1 (
    ".studio-env\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
) else (
    uv pip install --python ".studio-env\Scripts\python.exe" -r requirements.txt || goto failed
)

:launch
".studio-env\Scripts\python.exe" -m studio %*
if errorlevel 1 goto failed
exit /b 0

:failed
echo RFE Analytics Studio failed to start. See the error above.
pause
exit /b 1
