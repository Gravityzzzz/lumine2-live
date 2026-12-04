@echo off
chcp 65001 >nul
setlocal

rem ===========================================================================
rem  Lumine2 推理服务
rem  用法: start_llama.bat q8  /  q6  /  bf16   (默认 q8，最快)
rem ===========================================================================

set LLAMA_DIR=D:/ai/llama-b12948/bin12
set MODEL_DIR=D:/ai/models/Lumine2-self
set PORT=8099

set VARIANT=%1
if "%VARIANT%"=="" set VARIANT=q8

if /I "%VARIANT%"=="bf16" (
  set MODEL=%MODEL_DIR%/Lumine2-bf16.gguf
) else if /I "%VARIANT%"=="q6" (
  set MODEL=%MODEL_DIR%/Lumine2.Q6_K.gguf
) else (
  set MODEL=%MODEL_DIR%/Lumine2.Q8_0.gguf
)
set MMPROJ=%MODEL_DIR%/mmproj-Lumine2-bf16.gguf

if not exist "%LLAMA_DIR%/llama-server.exe" (
  echo [错误] 找不到 llama-server.exe: %LLAMA_DIR%
  exit /b 1
)
if not exist "%MODEL%" (
  echo [错误] 找不到模型: %MODEL%
  echo        可用: Lumine2-bf16.gguf / Lumine2.Q8_0.gguf / Lumine2.Q6_K.gguf
  exit /b 1
)

echo [1/2] 模型: %MODEL%
echo [2/2] 端口: %PORT%   推理中请勿关闭本窗口 (Ctrl+C 停止)

rem -sp 必须保留：输出里要能看到 <|action_start|> 等特殊 token，否则动作解析失败
rem --reasoning-format none：思考文本留在 content 里，和 Lumine2 的协议一致
"%LLAMA_DIR%/llama-server.exe" ^
  -m "%MODEL%" ^
  --mmproj "%MMPROJ%" ^
  -c 16384 -ngl 99 -fa on ^
  --jinja -sp --reasoning-format none ^
  --host 127.0.0.1 --port %PORT% -np 1

endlocal
