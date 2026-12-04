@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
title Lumine2 Live - Offline Push Self-Test

rem =====================================================================
rem  离线自检: 录 10 秒屏幕区域到 record_test.flv, 然后打印 ffmpeg 日志
rem  不联网 / 不需要推流码 / 不会碰 B 站
rem
rem  用法: push_bilibili_test.bat
rem  产物: scripts\record_test.flv    scripts\record_test.log
rem  退出码: 0 自检通过  1 找不到 ffmpeg  3 录制失败/产物缺失
rem =====================================================================

set "SCRIPT_DIR=%~dp0"
set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"
set "OUT_FILE=%SCRIPT_DIR%\record_test.flv"
set "LOG_FILE=%SCRIPT_DIR%\record_test.log"
set "TEST_SECONDS=10"
set "CAP_W=1920"
set "CAP_H=1080"
set "CAP_X=0"
set "CAP_Y=0"
set "FPS=30"
set "GOP=50"

set "PF86=%ProgramFiles(x86)%"
set "PF64=%ProgramFiles%"

echo ====================================================================
echo   Lumine2 Live  ^|  offline push self-test
echo   录制 %TEST_SECONDS% 秒 %CAP_W%x%CAP_H% 到 record_test.flv
echo   输出: %OUT_FILE%
echo ====================================================================

rem ---------------------------------------------------------------- 1. ffmpeg
set "FFMPEG="
for %%P in (ffmpeg.exe) do if not "%%~$PATH:P"=="" set "FFMPEG=%%~$PATH:P"

if not defined FFMPEG (
  for %%C in (
    "D:\ai\ffmpeg\bin\ffmpeg.exe"
    "D:\ffmpeg\bin\ffmpeg.exe"
    "C:\ffmpeg\bin\ffmpeg.exe"
    "C:\Program Files\ffmpeg\bin\ffmpeg.exe"
    "%LOCALAPPDATA%\Microsoft\WinGet\Links\ffmpeg.exe"
    "%USERPROFILE%\scoop\shims\ffmpeg.exe"
    "C:\ProgramData\chocolatey\bin\ffmpeg.exe"
  ) do (
    if not defined FFMPEG if exist "%%~C" set "FFMPEG=%%~C"
  )
)

if not defined FFMPEG (
  for /d %%D in ("%LOCALAPPDATA%\Microsoft\WinGet\Packages\Gyan.FFmpeg*") do (
    if not defined FFMPEG (
      for /d %%V in ("%%~D\ffmpeg-*") do (
        if not defined FFMPEG if exist "%%~V\bin\ffmpeg.exe" set "FFMPEG=%%~V\bin\ffmpeg.exe"
      )
    )
  )
)

if not defined FFMPEG goto :err_no_ffmpeg
"%FFMPEG%" -hide_banner -version >nul 2>&1
if errorlevel 1 goto :err_no_ffmpeg
echo [OK]  ffmpeg : %FFMPEG%
echo.

if exist "%OUT_FILE%" del /q "%OUT_FILE%" >nul 2>&1
if exist "%LOG_FILE%" del /q "%LOG_FILE%" >nul 2>&1

rem ------------------------------------------------------------ 2. 录制 10s
echo [..] 录制中 ^(gdigrab 桌面 %CAP_W%x%CAP_H%, %FPS%fps, %TEST_SECONDS%s^) ...
"%FFMPEG%" -hide_banner -loglevel info -stats -y ^
  -thread_queue_size 512 ^
  -f gdigrab -framerate %FPS% -offset_x %CAP_X% -offset_y %CAP_Y% -video_size %CAP_W%x%CAP_H% -draw_mouse 0 -i desktop ^
  -f lavfi -i anullsrc=channel_layout=stereo:sample_rate=48000 ^
  -t %TEST_SECONDS% ^
  -c:v libx264 -preset veryfast -tune zerolatency -g %GOP% -keyint_min %GOP% -sc_threshold 0 ^
  -b:v 6000k -maxrate 6000k -bufsize 12000k ^
  -pix_fmt yuv420p -profile:v high -level 4.1 ^
  -c:a aac -b:a 128k -ar 48000 -ac 2 ^
  -f flv "%OUT_FILE%" 2>"%LOG_FILE%"

set "RC=%ERRORLEVEL%"

rem ---------------------------------------------- 3. 打印前 10 秒 ffmpeg 日志
echo.
echo ================== ffmpeg log ^(%TEST_SECONDS%s^) ==================
if exist "%LOG_FILE%" (
  type "%LOG_FILE%"
) else (
  echo [WARN] 没有生成日志文件: %LOG_FILE%
)
echo ================== end of ffmpeg log ==================
echo.

rem ------------------------------------------------------------ 4. 校验产物
set "FAILED=0"
if not exist "%OUT_FILE%" set "FAILED=1"
if not "%RC%"=="0" set "FAILED=1"

if "%FAILED%"=="1" (
  echo [ERR] 自检失败: ffmpeg 退出码 %RC%
  echo        - 如果提示 gdigrab/desktop 相关错误, 确认是在有桌面的会话里运行
  echo          ^(RDP 断开的会话、服务账户、无头环境都抓不到桌面^)
  echo        - 如果提示编码器不存在, 说明装的是精简版 ffmpeg, 换 gyan.dev 的 full build
  exit /b 3
)

for %%F in ("%OUT_FILE%") do set "OUT_SIZE=%%~zF"
echo [OK]  自检通过: %OUT_FILE%  ^(%OUT_SIZE% 字节^)

rem 再探一次容器/码流, 确认是 H.264 + AAC 的 FLV
echo.
echo [..] 探测产物码流 ^(期望: h264 video + aac audio, 1920x1080^) ...
"%FFMPEG%" -hide_banner -i "%OUT_FILE%" 2>&1 | findstr /i "Stream Duration Video: Audio: h264 aac"
echo.
echo 提示: record_test.flv 可以直接用 PotPlayer / VLC / mpv 播来看画面是否正确
echo       画面黑屏 = 捕获区域错 ^(覆盖层没在 0,0 1920x1080^), 先跑 layout_windows.ps1
exit /b 0

rem ---------------------------------------------------------------- 错误出口
:err_no_ffmpeg
echo.
echo [ERR] 没有找到 ffmpeg.exe, 自检无法进行
echo.
echo   请任选一种方式安装:
echo   A^) winget install --id Gyan.FFmpeg -e --source winget
echo   B^) https://www.gyan.dev/ffmpeg/builds/ 下载 ffmpeg-release-full.7z
echo      解压到 D:\ai\ffmpeg  ^(得到 D:\ai\ffmpeg\bin\ffmpeg.exe^)
echo   C^) 把 ffmpeg 的 bin 目录加进系统 PATH, 重开 CMD
echo.
echo   验证:  ffmpeg -version
exit /b 1
