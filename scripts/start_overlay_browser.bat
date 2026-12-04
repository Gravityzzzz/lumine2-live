@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
title Lumine2 Live - Overlay Browser

rem =====================================================================
rem  用 Edge/Chrome 的 --app 模式打开覆盖层页面, 独立 user-data-dir
rem  默认: windowed, 1920x1080 @ (0,0)  ← 之后一定要跑 layout_windows.ps1 去边框
rem
rem  关于窗口标题 (重要):
rem    Chromium 没有 --title 参数, 没法在命令行指定窗口标题。
rem    --app=<url> 打开的窗口标题 = 页面 <title> 的内容。
rem    所以覆盖层页面必须写:  <title>Lumine2 Live</title>
rem    layout_windows.ps1 靠这个标题 (-OverlayTitle "Lumine2 Live") 找窗口。
rem
rem  关于 --kiosk (2025-12 实测结论):
rem    --kiosk 会把窗口铺满【整个物理屏幕】, 并且 Chromium 会把窗口拉回全屏,
rem    layout_windows.ps1 用 SetWindowPos 压不到 1920x1080 (实测会被立刻覆盖)。
rem    所以只有当你桌面分辨率正好是 1920x1080 时才用 kiosk;
rem    其它分辨率(2K/4K)请用默认的 windowed + 布局脚本, 才能得到真正的 1920x1080。
rem
rem  用法:  start_overlay_browser.bat                            窗口 1920x1080 (默认)
rem         start_overlay_browser.bat "" kiosk                    kiosk 全屏 (仅 1080p 桌面)
rem         start_overlay_browser.bat "" fullscreen               浏览器全屏 (同 kiosk 限制)
rem         start_overlay_browser.bat "http://127.0.0.1:9000/"    换地址
rem         start_overlay_browser.bat "" windowed print          自检: 只打印命令行
rem
rem  退出码: 0 已启动  1 找不到浏览器
rem =====================================================================

set "SCRIPT_DIR=%~dp0"
set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"

set "OVERLAY_URL=http://127.0.0.1:8765/"
if not "%~1"=="" set "OVERLAY_URL=%~1"

set "MODE=%~2"
if "%MODE%"=="" set "MODE=windowed"

rem 自检开关: 第 3 个参数给 print, 或者 MODE 直接写 print, 都只打印命令行不开窗口
rem   例: start_overlay_browser.bat "" windowed print
set "PRINTONLY=0"
if /i "%~3"=="print" set "PRINTONLY=1"
if /i "%MODE%"=="print" set "PRINTONLY=1"

set "WIN_W=1920"
set "WIN_H=1080"
set "WIN_X=0"
set "WIN_Y=0"
set "PROFILE_DIR=%LOCALAPPDATA%\lumine2-live\browser"

rem %ProgramFiles(x86)% 带括号, 直接写进 for 块会截断块, 先落到普通变量
set "PF86=%ProgramFiles(x86)%"
set "PF64=%ProgramFiles%"
set "PFLOCAL=%LOCALAPPDATA%"

echo ====================================================================
echo   Lumine2 Live  ^|  overlay browser
echo   url     : %OVERLAY_URL%
echo   mode    : %MODE%
echo   profile : %PROFILE_DIR%
echo ====================================================================

rem ---------------------------------------------------------------- 1. 浏览器
set "BROWSER="
set "BROWSER_NAME="

rem 优先 Edge (需求指定, Win10/11 自带)
for %%B in (
  "%PF86%\Microsoft\Edge\Application\msedge.exe"
  "%PF64%\Microsoft\Edge\Application\msedge.exe"
) do (
  if not defined BROWSER if exist "%%~B" (
    set "BROWSER=%%~B"
    set "BROWSER_NAME=Edge"
  )
)

rem 退回 Chrome
if not defined BROWSER (
  for %%B in (
    "%PF64%\Google\Chrome\Application\chrome.exe"
    "%PF86%\Google\Chrome\Application\chrome.exe"
    "%PFLOCAL%\Google\Chrome\Application\chrome.exe"
  ) do (
    if not defined BROWSER if exist "%%~B" (
      set "BROWSER=%%~B"
      set "BROWSER_NAME=Chrome"
    )
  )
)

if not defined BROWSER goto :err_no_browser
echo [OK]  browser : %BROWSER_NAME%  ^(%BROWSER%^)

rem ------------------------------------------------------- 2. 服务可达性预检
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='SilentlyContinue'; $c=New-Object Net.Sockets.TcpClient; $c.Connect('127.0.0.1',8765); if ($c.Connected) { $c.Close(); exit 0 } else { exit 1 }" >nul 2>&1
if errorlevel 1 (
  echo [WARN] 127.0.0.1:8765 现在没有响应 —— 覆盖层可能白屏。
  echo        先启动 FastAPI:  cd /d D:\ai\lumine2-live ^&^& uvicorn ...  ^(按你的启动方式^)
  echo        仍然继续打开浏览器 ^(窗口先开好, 服务起来后刷新 F5 即可^)...
  echo.
)

rem ------------------------------------------------------------ 3. 配置目录
if not exist "%PROFILE_DIR%" (
  mkdir "%PROFILE_DIR%" >nul 2>&1
  if errorlevel 1 (
    echo [WARN] 无法创建配置目录: %PROFILE_DIR%
  ) else (
    echo [OK]  创建独立配置目录: %PROFILE_DIR%
  )
)
if not exist "%PROFILE_DIR%" goto :err_no_profile

rem ------------------------------------------------------------ 4. 拼参数
rem 公共参数: 独立 profile + 关掉首次运行/翻译/崩溃气泡 + 别让后台标签降频
rem
rem 关于 --force-device-scale-factor=1 (重要):
rem   覆盖层页面是按 1920x1080 CSS 像素设计的, 而推流捕获的是 1920x1080 物理像素。
rem   Windows 显示缩放不是 100% 时 (常见 125%/150%), Chromium 的 CSS 像素 != 物理像素,
rem   --window-size=1920,1080 会变成 2880x1620 物理像素, 页面布局和捕获区域就对不上了。
rem   强制 scale factor = 1, 让 1 CSS px = 1 物理 px, 1920x1080 就是 1920x1080。
rem   如果你的显示器本来就是 100% 缩放, 它没有任何副作用; 非要关掉就删掉这一段参数。
set "COMMON=--user-data-dir=%PROFILE_DIR% --force-device-scale-factor=1 --no-first-run --no-default-browser-check --disable-session-crashed-bubble --disable-features=Translate,TranslateUI,MediaRouter --autoplay-policy=no-user-gesture-required --disable-background-timer-throttling --disable-renderer-backgrounding --disable-backgrounding-occluded-windows --disable-component-update"

rem 模式: kiosk(默认) | fullscreen | windowed | print(自检, 只打印命令行不开窗口)
rem 注意不要再改写 MODE 本身, 否则 print 会被后面的判断吃掉
rem 默认(含未知模式)一律走 windowed, 这是最不容易出错的一档
set "WINDOW_ARGS=--window-size=%WIN_W%,%WIN_H% --window-position=%WIN_X%,%WIN_Y%"
if /i "%MODE%"=="kiosk"      set "WINDOW_ARGS=--window-size=%WIN_W%,%WIN_H% --window-position=%WIN_X%,%WIN_Y% --kiosk"
if /i "%MODE%"=="fullscreen" set "WINDOW_ARGS=--window-size=%WIN_W%,%WIN_H% --window-position=%WIN_X%,%WIN_Y% --start-fullscreen"
if /i "%MODE%"=="kiosk"      goto :mode_resolved
if /i "%MODE%"=="print"      goto :mode_resolved
if /i "%MODE%"=="windowed"   goto :mode_resolved
if /i "%MODE%"=="fullscreen" goto :mode_resolved
echo [WARN] 未知模式 "%MODE%", 按 windowed 处理 ^(可选: windowed ^| kiosk ^| fullscreen ^| print^)
:mode_resolved

echo.
echo [..] 启动 %BROWSER_NAME% ^(app 模式, %MODE%^) ...
echo      窗口标题将取自页面 ^<title^>, 必须是: Lumine2 Live
echo.

rem 自检模式: 只打印将要执行的命令行, 不真的开浏览器
if "%PRINTONLY%"=="1" (
  echo [PRINT] 完整命令行 ^(自检, 不执行^):
  echo.
  echo   "%BROWSER%" --app="%OVERLAY_URL%" %WINDOW_ARGS% %COMMON%
  echo.
  exit /b 0
)

start "" "%BROWSER%" --app="%OVERLAY_URL%" %WINDOW_ARGS% %COMMON%

if errorlevel 1 goto :err_launch

echo [OK]  已发出启动命令
echo.
echo 后续步骤:
echo   1^) 等页面加载完 ^(全屏 1920x1080 节目画面^)
echo   2^) 跑 powershell -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%\layout_windows.ps1"
echo      让窗口精确对齐 0,0 1920x1080 无边框 ^(默认 windowed 模式下必须跑这步^)
echo   3^) 跑 push_bilibili.bat 开始推流
echo.
echo 关闭覆盖层: Alt+F4; 或任务管理器结束 msedge.exe
echo 提示: 布局脚本去边框后就是"节目画面"的正确形态; 页面刷新后建议重跑一次布局脚本
exit /b 0

rem ---------------------------------------------------------------- 错误出口
:err_no_browser
echo.
echo [ERR] 没找到 msedge.exe, 也没找到 chrome.exe
echo.
echo   期望路径之一:
echo     %PF86%\Microsoft\Edge\Application\msedge.exe
echo     %PF64%\Microsoft\Edge\Application\msedge.exe
echo     %PF64%\Google\Chrome\Application\chrome.exe
echo     %PF86%\Google\Chrome\Application\chrome.exe
echo     %PFLOCAL%\Google\Chrome\Application\chrome.exe
echo.
echo   修复: 安装 Microsoft Edge ^(Win10/11 一般自带^) 或 Google Chrome,
echo         或者把本脚本里的 for 列表改成你自己的浏览器路径。
exit /b 1

:err_no_profile
echo.
echo [ERR] 独立的 user-data-dir 建不出来, 拒绝启动以免污染你的日常浏览器配置
echo       路径: %PROFILE_DIR%
echo       手动建一下这个目录, 或者检查 %LOCALAPPDATA% 权限。
exit /b 1

:err_launch
echo [ERR] 浏览器启动失败 ^(exit=%ERRORLEVEL%^)
exit /b 1
