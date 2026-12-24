@echo off
setlocal
cd /d "%~dp0" || exit /b 1
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PY=.venv-news\Scripts\python.exe"
if exist "%PY%" goto check
echo Preparing ATLAS News. Requires 64-bit Python 3.12 with the py launcher.
py -3.12 -m venv .venv-news || goto fail
:check
"%PY%" -c "import struct,sys; sys.exit(0 if struct.calcsize('P')==8 and sys.version_info[:2]==(3,12) else 1)" || goto fail
if exist ".venv-news\ready-0.3.19" goto model
"%PY%" -m pip install --require-hashes --only-binary=:all: -r requirements-windows.txt || goto fail
"%PY%" -c "import llama_cpp" || goto fail
echo ready > ".venv-news\ready-0.3.19"
:model
echo Checking Qwen model. First download is about 491 MB.
"%PY%" local_ai.py --prepare || goto fail
"%PY%" local_ai.py || goto fail
choice /C YN /M "Start read-only Fed RSS monitoring every 5 minutes"
if errorlevel 2 exit /b 0
if not errorlevel 1 exit /b 0
"%PY%" local_ai.py --watch
if errorlevel 1 goto fail
exit /b 0
:fail
echo ATLAS News could not start. See details above.
pause
exit /b 1
