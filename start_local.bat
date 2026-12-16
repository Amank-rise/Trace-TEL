@echo off
REM =============================================================================
REM  TRACE-TEL — Bare-Metal Local Startup Script (Windows)
REM =============================================================================
REM  Usage:  start_local.bat
REM  Starts the FastAPI backend and Vite frontend dev server natively.
REM  PostgreSQL must already be running (use Docker Compose for a managed DB).
REM =============================================================================

setlocal EnableDelayedExpansion

echo.
echo  ╔══════════════════════════════════════════════╗
echo  ║        TRACE-TEL  Local Startup              ║
echo  ║  AIR-GAPPED FORENSIC ANALYSIS PLATFORM       ║
echo  ╚══════════════════════════════════════════════╝
echo.

set "SCRIPT_DIR=%~dp0"

REM -----------------------------------------------------------------------------
REM 1. Check Python 3.12+
REM -----------------------------------------------------------------------------
echo [1/5] Checking Python version...
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: python not found. Install Python 3.12+ and try again.
    pause
    exit /b 1
)
for /f "tokens=2 delims= " %%v in ('python --version 2^>^&1') do set PYTHON_VER=%%v
echo   OK: Python %PYTHON_VER%

REM -----------------------------------------------------------------------------
REM 2. Check Node.js 20+
REM -----------------------------------------------------------------------------
echo [2/5] Checking Node.js version...
node --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: node not found. Install Node.js 20+ and try again.
    pause
    exit /b 1
)
for /f %%v in ('node --version') do set NODE_VER=%%v
echo   OK: Node.js %NODE_VER%

REM -----------------------------------------------------------------------------
REM 3. Copy .env if it doesn't exist
REM -----------------------------------------------------------------------------
echo [3/5] Checking environment file...
if not exist "%SCRIPT_DIR%.env" (
    copy "%SCRIPT_DIR%.env.example" "%SCRIPT_DIR%.env" >nul
    echo   WARNING: .env created from .env.example.
    echo   ACTION REQUIRED: Edit .env, set unique database/JWT secrets, and configure
    echo   INITIAL_ADMIN_PASSWORD for an empty database, then re-run.
    pause
    exit /b 1
) else (
    echo   OK: .env exists
)

REM -----------------------------------------------------------------------------
REM 4. Install backend dependencies
REM -----------------------------------------------------------------------------
echo [4/5] Installing backend dependencies...
cd /d "%SCRIPT_DIR%backend"

if not exist ".venv" (
    python -m venv .venv
    echo   Created virtual environment at backend\.venv
)

call .venv\Scripts\activate.bat
pip install --quiet --upgrade pip
pip install --quiet -e ".[dev]"
echo   OK: Backend dependencies installed

REM Apply schema changes before application startup; fail closed on migration errors.
echo   Applying database migrations...
.venv\Scripts\python.exe -m alembic -c alembic.ini upgrade head
if errorlevel 1 (
    echo ERROR: Database migrations failed. The backend will not be started.
    pause
    exit /b 1
)
echo   OK: Database schema is current

REM -----------------------------------------------------------------------------
REM 5. Install frontend dependencies
REM -----------------------------------------------------------------------------
echo [5/5] Installing frontend dependencies...
cd /d "%SCRIPT_DIR%frontend"
call npm install --silent
echo   OK: Frontend dependencies installed

REM -----------------------------------------------------------------------------
REM Create data directories
REM -----------------------------------------------------------------------------
if not exist "%SCRIPT_DIR%backend\data\vault" mkdir "%SCRIPT_DIR%backend\data\vault"
if not exist "%SCRIPT_DIR%backend\data\analytical" mkdir "%SCRIPT_DIR%backend\data\analytical"

REM -----------------------------------------------------------------------------
REM Start services in separate windows
REM -----------------------------------------------------------------------------
echo.
echo Starting services...
echo.

REM Start backend
cd /d "%SCRIPT_DIR%backend"
start "TRACE-TEL Backend" cmd /k "call .venv\Scripts\activate.bat && uvicorn app.main:app --reload --port 8000 --host 127.0.0.1 --limit-concurrency 32 --timeout-keep-alive 5"

REM Wait briefly for backend
timeout /t 3 /nobreak >nul

REM Start frontend
cd /d "%SCRIPT_DIR%frontend"
start "TRACE-TEL Frontend" cmd /k "npm run dev"

echo.
echo  ═══════════════════════════════════════════════
echo   TRACE-TEL is starting!
echo.
echo   Frontend:   http://localhost:5173
echo   Backend:    http://localhost:8000
echo   API Docs:   http://localhost:8000/api/docs
echo.
echo   Close the opened terminal windows to stop services.
echo  ═══════════════════════════════════════════════
echo.

pause
endlocal
