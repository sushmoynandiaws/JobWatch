@echo off
cd /d "%~dp0"
if not exist ocr\node_modules\tesseract.js (
  call npm --prefix ocr ci --ignore-scripts
  if errorlevel 1 exit /b 1
)
if not exist web\node_modules (
  call npm --prefix web ci
  if errorlevel 1 exit /b 1
)
call uv run --locked python -m app.semantic
if errorlevel 1 echo Local AI unavailable. Continuing with text and OCR.
call uv run --locked python -m app.local_ai
if errorlevel 1 echo Local Gateway unavailable. Continuing with local matching.
call npm --prefix web run build
if errorlevel 1 exit /b 1
echo Open http://127.0.0.1:8765
uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8765
