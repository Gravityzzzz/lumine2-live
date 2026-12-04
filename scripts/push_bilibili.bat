@echo off
chcp 65001 >nul
setlocal EnableExtensions EnableDelayedExpansion
title Lumine2 Live - Bilibili RTMP Push

rem =====================================================================
rem  Lumine2 Live / Bilibili RTMP push
rem  把屏幕左上角 1920x1080 区域用 ffmpeg(gdigrab) 推给 B 站 RTMP
rem  视频: libx264 H.264 veryfast+zerolatency, 6000k, GOP 50
rem  音频: AAC 48k stereo (anullsrc 静音垫轨, B 站要求必须有音轨)
rem
rem  用法:  push_bilibili.bat                  使用环境变量 BILI_RTMP_URL
rem         push_bilibili.bat "rtmp://.../..." 使用第一个参数当推流地址
rem
rem  退出码: 0 正常结束  1 找不到 ffmpeg / ffmpeg 报错  2 缺少推流地址
rem =====================================================================

set "SCRIPT_DIR=%~dp0"
set "SCRIPT_DIR=%SCRIPT_DIR:~0,-1%"

set "CAP_W=1920"
set "CAP_H=1080"
set "CAP_X=0"
set "CAP_Y=0"
set "FPS=30"
set "GOP=50"
set "V_BITRATE=6000k"
set "MAXRATE=6000k"
set "BUFSIZE=12000k"
set "A_BITRATE=128k"
rem RTMP 协议缓冲, 单位毫秒. ffmpeg 默认 3000 (=3 秒延迟!), 低延迟推流必须压小
rem 200 适合家宽; 网络抖动大就调到 500~1000; 内网/专线可以试 0
set "RTMP_BUFFER=200"

rem %ProgramFiles(x86)% 里有括号, 不能直接写进 for 块(会被当成块结束), 先落到普通变量
set "PF86=%ProgramFiles(x86)%"
set "PF64=%ProgramFiles%"
set "PFROOT=%ProgramData%"

echo ====================================================================
echo   Lumine2 Live  ^|  Bilibili RTMP push
echo   script : %SCRIPT_DIR%
echo   region : %CAP_X%,%CAP_Y% %CAP_W%x%CAP_H% @ %FPS%fps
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

rem winget 装的 Gyan 构建是 versioned 子目录: ...\Gyan.FFmpeg_xxx\ffmpeg-8.1.1-full_build\bin\ffmpeg.exe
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

rem ------------------------------------------------------------ 2. 推流地址
if not "%~1"=="" set "BILI_RTMP_URL=%~1"

if not defined BILI_RTMP_URL goto :err_no_url
if "%BILI_RTMP_URL%"=="" goto :err_no_url

rem 只打印协议头和长度, 绝不回显 stream key
set "URL_TAIL=%BILI_RTMP_URL:~7%"
if /i "%BILI_RTMP_URL:~0,7%"=="rtmp://" (
  set "URL_SCHEME=rtmp"
) else if /i "%BILI_RTMP_URL:~0,8%"=="rtmps://" (
  set "URL_SCHEME=rtmps"
) else (
  set "URL_SCHEME=unknown"
  echo [WARN] BILI_RTMP_URL 不以 rtmp:// 或 rtmps:// 开头, 请确认粘贴完整
)

set "URL_LEN=0"
set "URL_SCAN=%BILI_RTMP_URL%"
:url_len_loop
if not defined URL_SCAN goto :url_len_done
set "URL_SCAN=%URL_SCAN:~1%"
set /a URL_LEN+=1
goto url_len_loop
:url_len_done
set "URL_SCAN="
set "URL_TAIL="
echo [OK]  rtmp   : %URL_SCHEME%://***  ^(长度 %URL_LEN% 字符, 推流密钥已隐藏^)

rem ---------------------------------------------------------------- 3. 推流
echo.
echo [..] 正在启动编码器, 按 Ctrl+C 停止推流
echo --------------------------------------------------------------------
"%FFMPEG%" -hide_banner -loglevel warning -stats ^
  -thread_queue_size 512 ^
  -f gdigrab -framerate %FPS% -offset_x %CAP_X% -offset_y %CAP_Y% -video_size %CAP_W%x%CAP_H% -draw_mouse 0 -i desktop ^
  -f lavfi -i anullsrc=channel_layout=stereo:sample_rate=48000 ^
  -c:v libx264 -preset veryfast -tune zerolatency -g %GOP% -keyint_min %GOP% -sc_threshold 0 ^
  -b:v %V_BITRATE% -maxrate %MAXRATE% -bufsize %BUFSIZE% ^
  -pix_fmt yuv420p -profile:v high -level 4.1 ^
  -c:a aac -b:a %A_BITRATE% -ar 48000 -ac 2 ^
  -f flv -flvflags no_duration_filesize -rtmp_buffer %RTMP_BUFFER% -tcp_nodelay 1 ^
  "%BILI_RTMP_URL%"

set "RC=%ERRORLEVEL%"
echo --------------------------------------------------------------------
if "%RC%"=="0" (
  echo [OK]  推流已正常结束
  echo.
  echo 提示: 直播画面黑屏 -^> 覆盖层浏览器没全屏到 0,0 1920x1080, 先跑 layout_windows.ps1
  exit /b 0
)

rem ffmpeg 对部分错误会返回很大的负数(内部 AVERROR, 实测见过 -22 / -1330794744),
rem 所以统一归一化成 1 返回, 外层用 if errorlevel 1 才能可靠判断失败
echo [ERR] ffmpeg 未正常结束 ^(原始退出码 %RC%^)
echo        常见原因:
echo          401 / 403 / auth failed   -^> 推流地址或密钥错, 或直播间没开播
echo          连接超时 / Input/output   -^> 网络问题, 检查上行带宽和防火墙
echo          Device or resource busy   -^> 别的程序占着桌面/编码器
echo          Protocol not found        -^> 地址不是 rtmp:// 或 rtmps:// 开头
echo.
echo 提示: 先跑 push_bilibili_test.bat 离线自检, 排除抓屏/编码问题
exit /b 1

rem ---------------------------------------------------------------- 错误出口
:err_no_ffmpeg
echo.
echo [ERR] 没有找到 ffmpeg.exe
echo.
echo   请任选一种方式安装, 然后重新打开本脚本:
echo.
echo   A^) winget  ^(Win10 1809+ / Win11 自带^):
echo        winget install --id Gyan.FFmpeg -e --source winget
echo.
echo   B^) 手动 zip:
echo        1. 打开 https://www.gyan.dev/ffmpeg/builds/ 下载 ffmpeg-release-full.7z
echo        2. 解压到 D:\ai\ffmpeg  ^(里面应当是 bin\ffmpeg.exe^)
echo        3. 本脚本会自动识别: D:\ai\ffmpeg\bin\ffmpeg.exe
echo.
echo   C^) 或者把 ffmpeg 的 bin 目录加进系统 PATH, 重开 CMD 再运行
echo.
echo   安装完可以这样验证:  ffmpeg -version
exit /b 1

:err_no_url
echo.
echo [ERR] 没有拿到 B 站推流地址
echo.
echo   方式一 ^(推荐^): 设置环境变量后双击运行
echo        setx BILI_RTMP_URL "rtmp://push.bilibili.com/live/...?key=..."
echo        然后重新打开一个新的 CMD 窗口再运行本脚本
echo.
echo   方式二: 直接把地址当参数传进来 ^(注意加引号^)
echo        push_bilibili.bat "rtmp://push.bilibili.com/live/...?key=..."
echo.
echo   推流地址在: B 站直播中心 -^> 我的直播间 -^> 开播设置 -^> 第三方推流
echo   注意: 推流密钥等同于直播间控制权, 不要截图/不要提交到 git.
exit /b 2
