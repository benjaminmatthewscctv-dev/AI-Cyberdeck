@echo off
rem One-time download (needs internet). Usage: setup-windows.bat texas     (or: us, illinois, oklahoma, planet ...)
cd /d "%~dp0"
if "%~1"=="" ( echo Usage: setup-windows.bat REGION   e.g. setup-windows.bat texas & echo List regions: py -3 offline_map.py regions & pause & exit /b 1 )
set PY=python
where py >nul 2>nul && set PY=py -3
%PY% -m pip install --upgrade osmium || ( echo pip install osmium failed & pause & exit /b 1 )
%PY% offline_map.py setup --region %*
pause
