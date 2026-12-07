@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

echo ====================================
echo Start SuperBizAgent
echo ====================================
echo.

REM Check uv (optional; fall back to pip)
echo [1/6] Check package manager...
where uv >nul 2>&1
if errorlevel 1 (
    echo [INFO] uv not found, using pip
    echo [TIP] Install uv for faster setup: pip install uv
    set USE_UV=0
) else (
    echo [OK] uv detected
    set USE_UV=1
)
echo.

REM Ensure Python version file
echo [2/6] Configure Python version...
if exist .python-version (
    set /p PYTHON_VERSION=<.python-version
    echo [INFO] Configured version: !PYTHON_VERSION!
    echo !PYTHON_VERSION! | findstr /C:"3.10" >nul
    if not errorlevel 1 (
        echo [WARN] Python 3.10 is unsupported, updating to 3.13...
        echo 3.13> .python-version
        echo [OK] Updated to Python 3.13
    )
) else (
    echo [INFO] Creating .python-version...
    echo 3.13> .python-version
)
echo.

REM Create or sync virtual environment
echo [3/6] Create or sync virtual environment...
if exist .venv\Scripts\python.exe (
    echo [INFO] Virtual environment exists, syncing...
    if "!USE_UV!"=="1" (
        uv sync 2>nul
        if errorlevel 1 (
            echo [WARN] uv sync failed, using pip...
            .venv\Scripts\python.exe -m pip install -e . -q
        ) else (
            echo [OK] uv sync completed
        )
    ) else (
        echo [INFO] Updating dependencies with pip...
        .venv\Scripts\python.exe -m pip install -e . -q
    )
) else (
    echo [INFO] Creating new virtual environment...
    if "!USE_UV!"=="1" (
        echo [INFO] Trying uv sync...
        uv sync 2>nul
        if not errorlevel 1 (
            echo [OK] Created with uv
            goto :venv_created
        )
        echo [WARN] uv sync failed, falling back to venv...
    )
    echo [INFO] Using python -m venv...
    python -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment
        echo [TIP] Install Python 3.11 or newer
        pause
        exit /b 1
    )
    echo [INFO] Installing dependencies, this may take a few minutes...
    .venv\Scripts\python.exe -m pip install --upgrade pip -q
    .venv\Scripts\python.exe -m pip install -e . -q
    if errorlevel 1 (
        echo [ERROR] Dependency installation failed
        pause
        exit /b 1
    )
    echo [OK] Virtual environment created
)

:venv_created
echo [OK] Virtual environment ready
echo.

set PYTHON_CMD=.venv\Scripts\python.exe

echo [4/6] Start Milvus...
docker ps --format "{{.Names}}" | findstr "milvus-standalone" >nul 2>&1
if not errorlevel 1 (
    echo [INFO] Milvus container already running
) else (
    docker compose -f vector-database.yml up -d
    if errorlevel 1 (
        echo [ERROR] Docker failed. Start Docker Desktop first.
        pause
        exit /b 1
    )
    echo [INFO] Waiting for Milvus, 10 seconds...
    timeout /t 10 /nobreak >nul
)
echo [OK] Milvus ready
echo.

echo [5/6] Start CLS MCP server...
start "CLS MCP Server" /min %PYTHON_CMD% mcp_servers/cls_server.py
timeout /t 2 /nobreak >nul
echo [OK] CLS MCP started
echo.

echo [6/6] Start Monitor MCP server...
start "Monitor MCP Server" /min %PYTHON_CMD% mcp_servers/monitor_server.py
timeout /t 2 /nobreak >nul
echo [OK] Monitor MCP started
echo.

echo [7/8] Start FastAPI...
start "SuperBizAgent API" %PYTHON_CMD% -m uvicorn app.main:app --host 0.0.0.0 --port 9900
echo [INFO] Waiting for API, 15 seconds...
timeout /t 15 /nobreak >nul
echo.

echo [INFO] Checking service health...
curl -s http://localhost:9900/health >nul 2>&1
if errorlevel 1 (
    echo [WARN] API may not be ready yet
) else (
    echo [OK] FastAPI is healthy
    echo.
    echo [8/8] Upload docs to vector store...
    for %%f in (aiops-docs\*.md) do (
        echo   Upload: %%~nxf
        curl -s -X POST http://localhost:9900/api/upload -F "file=@%%f" >nul 2>&1
    )
    echo [OK] Document upload finished
)

echo.
echo ====================================
echo All services started
echo ====================================
echo Web UI: http://localhost:9900
echo API docs: http://localhost:9900/docs
echo Logs: logs\app_*.log
echo Stop: stop-windows.bat
echo ====================================
pause
