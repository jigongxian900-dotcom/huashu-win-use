@echo off
REM huashu-win-use 环境安装（自动定位 Python，无硬编码路径，依赖已满足则不安装）
setlocal
set "SKILL_DIR=%~dp0"
set "RUNTIME=%LOCALAPPDATA%\huashu-win-use\venv"
if defined PYTHON_BIN goto check
if exist "%RUNTIME%\Scripts\python.exe" goto local
where uv >nul 2>&1
if errorlevel 1 (
  python -m venv "%RUNTIME%" || exit /b 1
) else (
  uv venv --python 3.12 "%RUNTIME%" || exit /b 1
)
:local
set "PYTHON_BIN=%RUNTIME%\Scripts\python.exe"
:check
"%PYTHON_BIN%" -c "import win32gui, PIL, pywinauto" >nul 2>&1 && goto ready
where uv >nul 2>&1
if errorlevel 1 (
  "%PYTHON_BIN%" -m pip install -r "%SKILL_DIR%requirements.txt" || exit /b 1
) else (
  uv pip install --python "%PYTHON_BIN%" -r "%SKILL_DIR%requirements.txt" || exit /b 1
)
:ready
"%PYTHON_BIN%" -c "import win32gui, PIL, pywinauto" || exit /b 1
echo Run in PowerShell: ^& "%SKILL_DIR%win.ps1" --help
