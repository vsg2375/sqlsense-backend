@echo off
cd /d "%~dp0"

echo [setup] Loading .env...
for /f "tokens=1,2 delims==" %%a in (.env) do set %%a=%%b

if "%GEMINI_API_KEY%"=="" (
    echo ERROR: GEMINI_API_KEY not found in .env
    pause
    exit /b 1
)

echo [setup] GEMINI_API_KEY loaded OK
echo [server] Starting on http://localhost:8000
echo [server] Press Ctrl+C to stop
echo.

uvicorn main:app --port 8000