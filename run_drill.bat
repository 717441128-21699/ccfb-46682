@echo off
rem Run the full south-to-north season drill (Windows wrapper).
rem Extra arguments are passed through, e.g. run_drill.bat --beekeepers 120
setlocal
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %ERRORLEVEL%==0 (
    py -3 -X utf8 drill.py %*
) else (
    python -X utf8 drill.py %*
)
endlocal
