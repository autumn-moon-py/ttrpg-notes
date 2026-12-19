@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title 跑团实时转写

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
set "LLM_DISABLED=1"

if not exist ".venv\Scripts\python.exe" (
    echo 虚拟环境不存在，请先运行 install.ps1 初始化环境。
    pause
    exit /b 1
)

echo.
echo ==========================================
echo   跑团实时转写
echo ==========================================
echo.
echo 选择规则包：
echo   [1] 克苏鲁的呼唤 7 版（coc7）
echo   [2] 狩魂者 TRPG（shouhunzhe）
set /p "RULE_CHOICE=请输入编号（直接回车默认 1）："
set "RULEBOOK=coc7"
if "%RULE_CHOICE%"=="2" set "RULEBOOK=shouhunzhe"

echo.
echo 选择音频来源：
echo   [1] 麦克风 + 系统声（默认）
echo   [2] Cueboard 按说话人分流
set /p "INPUT_CHOICE=请输入编号（直接回车默认 1）："
set "INPUT=mic"
if "%INPUT_CHOICE%"=="2" set "INPUT=cueboard"

echo.
set /p "MODULE=模组词表名（如 module_tinda，直接回车跳过）："

set "PS=powershell"
where pwsh >nul 2>nul
if not errorlevel 1 set "PS=pwsh"

echo.
echo 正在启动：规则包=%RULEBOOK%，输入=%INPUT%
if "%MODULE%"=="" (
    "%PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_live.ps1" -Rulebook "%RULEBOOK%" -Input "%INPUT%"
) else (
    "%PS%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_live.ps1" -Rulebook "%RULEBOOK%" -Input "%INPUT%" -Module "%MODULE%"
)
if errorlevel 1 pause
