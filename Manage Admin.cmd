@echo off
cd /d "%~dp0"
uv run --locked python -m app.admin
pause
