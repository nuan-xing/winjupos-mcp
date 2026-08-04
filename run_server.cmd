@echo off
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
if not exist "%~dp0.venv\Scripts\python.exe" (
  echo WinJUPOS MCP virtual environment is missing. Run: py -3.11 -m venv .venv 1>&2
  exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -m winjupos_mcp.server
