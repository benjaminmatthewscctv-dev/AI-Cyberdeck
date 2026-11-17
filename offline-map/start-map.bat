@echo off
rem Starts the offline map and opens it in the browser. Close this window to stop it.
cd /d "%~dp0"
where py >nul 2>nul && (py -3 offline_map.py serve --open %*) || (python offline_map.py serve --open %*)
pause
