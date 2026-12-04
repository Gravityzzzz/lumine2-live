@echo off
chcp 65001 >nul
setlocal

rem ===========================================================================
rem  Lumine2 直播主程序：抓屏 → 模型 → 键鼠注入 → 覆盖层
rem  用法: run_live.bat [--dry-run]
rem         --dry-run  只跑推理和画面，不注入任何键鼠（安全调试）
rem ===========================================================================

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
  echo [错误] 找不到虚拟环境 .venv
  echo        先执行: python -m venv .venv
  exit /b 1
)

rem 确认推理服务在线
curl -s --noproxy "*" --max-time 3 http://127.0.0.1:8099/health >nul 2>&1
if errorlevel 1 (
  echo [警告] 推理服务 8099 没响应，先另开一个窗口运行: start_llama.bat
  echo        仍然继续启动覆盖层...
)

echo 覆盖层地址: http://127.0.0.1:8766/
echo 停止生成: Ctrl+F12
echo.

.venv\Scripts\python.exe -m live.main %*
endlocal
