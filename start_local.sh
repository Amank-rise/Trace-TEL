#!/bin/bash
# =============================================================================
# TRACE-TEL — Bare-Metal Local Startup Script (Linux / macOS)
# =============================================================================
# Usage:  ./start_local.sh
# Starts the FastAPI backend and Vite frontend dev server natively.
# PostgreSQL must already be running (use Docker Compose for a managed DB).
# =============================================================================

set -e

# Colour helpers
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
CYAN='\033[0;36m'
NC='\033[0m' # No Colour

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo ""
echo -e "${CYAN}╔══════════════════════════════════════════════╗${NC}"
echo -e "${CYAN}║        TRACE-TEL  Local Startup              ║${NC}"
echo -e "${CYAN}║  AIR-GAPPED FORENSIC ANALYSIS PLATFORM       ║${NC}"
echo -e "${CYAN}╚══════════════════════════════════════════════╝${NC}"
echo ""

# -----------------------------------------------------------------------------
# 1. Check Python 3.12+
# -----------------------------------------------------------------------------
echo -e "${YELLOW}[1/5] Checking Python version...${NC}"
if ! command -v python3 &>/dev/null; then
    echo -e "${RED}ERROR: python3 not found. Install Python 3.12+ and try again.${NC}"
    exit 1
fi

PYTHON_VERSION=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
PYTHON_MAJOR=$(echo "$PYTHON_VERSION" | cut -d. -f1)
PYTHON_MINOR=$(echo "$PYTHON_VERSION" | cut -d. -f2)

if [ "$PYTHON_MAJOR" -lt 3 ] || { [ "$PYTHON_MAJOR" -eq 3 ] && [ "$PYTHON_MINOR" -lt 12 ]; }; then
    echo -e "${RED}ERROR: Python 3.12+ required. Found: $PYTHON_VERSION${NC}"
    exit 1
fi
echo -e "${GREEN}  ✓ Python $PYTHON_VERSION${NC}"

# -----------------------------------------------------------------------------
# 2. Check Node.js 20+
# -----------------------------------------------------------------------------
echo -e "${YELLOW}[2/5] Checking Node.js version...${NC}"
if ! command -v node &>/dev/null; then
    echo -e "${RED}ERROR: node not found. Install Node.js 20+ and try again.${NC}"
    exit 1
fi

NODE_VERSION=$(node -e "process.stdout.write(process.version.replace('v',''))")
NODE_MAJOR=$(echo "$NODE_VERSION" | cut -d. -f1)

if [ "$NODE_MAJOR" -lt 20 ]; then
    echo -e "${RED}ERROR: Node.js 20+ required. Found: v$NODE_VERSION${NC}"
    exit 1
fi
echo -e "${GREEN}  ✓ Node.js v$NODE_VERSION${NC}"

# -----------------------------------------------------------------------------
# 3. Copy .env if it doesn't exist
# -----------------------------------------------------------------------------
echo -e "${YELLOW}[3/5] Checking environment file...${NC}"
if [ ! -f "$SCRIPT_DIR/.env" ]; then
    cp "$SCRIPT_DIR/.env.example" "$SCRIPT_DIR/.env"
    echo -e "${YELLOW}  ⚠  .env created from .env.example.${NC}"
    echo -e "${YELLOW}     Configure database credentials, JWT_SECRET, and (for an empty database)${NC}"
    echo -e "${YELLOW}     INITIAL_ADMIN_PASSWORD before continuing.${NC}"
    echo ""
    echo -e "${RED}  ACTION REQUIRED: Edit .env and configure unique secrets before re-running.${NC}"
    exit 1
else
    echo -e "${GREEN}  ✓ .env exists${NC}"
fi

# -----------------------------------------------------------------------------
# 4. Install backend dependencies
# -----------------------------------------------------------------------------
echo -e "${YELLOW}[4/5] Installing backend dependencies...${NC}"
cd "$SCRIPT_DIR/backend"

if [ ! -d ".venv" ]; then
    python3 -m venv .venv
    echo -e "${GREEN}  ✓ Virtual environment created at backend/.venv${NC}"
fi

# shellcheck disable=SC1091
source .venv/bin/activate
pip install --quiet --upgrade pip
pip install --quiet -e ".[dev]"
echo -e "${GREEN}  ✓ Backend dependencies installed${NC}"

# Apply schema changes before application startup; fail closed on migration errors.
python -m alembic -c alembic.ini upgrade head
echo -e "${GREEN}  ✓ Database schema is current${NC}"

# -----------------------------------------------------------------------------
# 5. Install frontend dependencies
# -----------------------------------------------------------------------------
echo -e "${YELLOW}[5/5] Installing frontend dependencies...${NC}"
cd "$SCRIPT_DIR/frontend"
npm install --silent
echo -e "${GREEN}  ✓ Frontend dependencies installed${NC}"

# -----------------------------------------------------------------------------
# Start services
# -----------------------------------------------------------------------------
echo ""
echo -e "${CYAN}Starting services...${NC}"
echo ""

# Create data directories
mkdir -p "$SCRIPT_DIR/backend/data/vault"
mkdir -p "$SCRIPT_DIR/backend/data/analytical"

# Start backend in background
cd "$SCRIPT_DIR/backend"
# shellcheck disable=SC1091
source .venv/bin/activate
uvicorn app.main:app --reload --port 8000 --host 127.0.0.1 --limit-concurrency 32 --timeout-keep-alive 5 &
BACKEND_PID=$!
echo -e "${GREEN}  ✓ Backend started (PID $BACKEND_PID)${NC}"

# Wait briefly for backend to be ready
sleep 2

# Start frontend dev server in background
cd "$SCRIPT_DIR/frontend"
npm run dev &
FRONTEND_PID=$!
echo -e "${GREEN}  ✓ Frontend started (PID $FRONTEND_PID)${NC}"

echo ""
echo -e "${CYAN}═══════════════════════════════════════════════${NC}"
echo -e "${GREEN}  TRACE-TEL is running!${NC}"
echo ""
echo -e "  Frontend:   ${CYAN}http://localhost:5173${NC}"
echo -e "  Backend:    ${CYAN}http://localhost:8000${NC}"
echo -e "  API Docs:   ${CYAN}http://localhost:8000/api/docs${NC}"
echo ""
echo -e "${YELLOW}  Press Ctrl+C to stop all services.${NC}"
echo -e "${CYAN}═══════════════════════════════════════════════${NC}"
echo ""

# Trap Ctrl+C and kill both processes
trap "echo ''; echo 'Stopping TRACE-TEL...'; kill $BACKEND_PID $FRONTEND_PID 2>/dev/null; exit 0" INT TERM

# Wait for both background processes
wait $BACKEND_PID $FRONTEND_PID
