@echo off
title Fathom v3.2.0 - Autonomous AI Agent
echo =======================================================
echo   FATHOM AI - Modern Local-First Desktop Assistant
echo =======================================================
echo.

REM 1. Set working directory
cd /d "%~dp0"

REM 2. Check virtual environment
if not exist "venv\Scripts\python.exe" (
    echo [ERROR] No se encuentra el entorno virtual.
    echo         Ejecuta: setup_nova.bat
    pause
    exit /b 1
)

REM 3. Launch Modern Clean Webview UI
echo [OK] Iniciando Fathom Modern UI (el modelo se carga solo al usarlo)...
start "Fathom v3.2.0" venv\Scripts\pythonw.exe ui\app_modern.py
exit
