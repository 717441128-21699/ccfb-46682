@echo off
rem Start the FastAPI reservation service (Windows wrapper).
rem Extra arguments are passed through, e.g. run_server.bat --port 9000
setlocal
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul
if %ERRORLEVEL%==0 (
    py -3 -X utf8 -m uvicorn app.main:app --host 0.0.0.0 --port 8000 %*
) else (
    python -X utf8 -m uvicorn app.main:app --host 0.0.0.0 --port 8000 %*
)
endlocal
