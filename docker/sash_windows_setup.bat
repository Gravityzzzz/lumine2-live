@echo off
rem Native Windows SASH (PR#6 portable path) setup for RTX 4090 SM89.
setlocal
set UV_CACHE_DIR=D:\ai\.cache\uv
set TRITON_CACHE_DIR=D:\ai\.cache\triton
set XDG_CACHE_HOME=D:\ai\.cache\xdg
set HF_HOME=D:\ai\.cache\hf
set TEMP=D:\ai\.cache\tmp
set TMP=D:\ai\.cache\tmp
if not exist "D:\ai\.cache\tmp" mkdir "D:\ai\.cache\tmp"
cd /d D:\ai\lumine2-live
echo == [1/4] venv python 3.13
"D:\ai\lumine2-live\.venv\Scripts\python.exe" -m uv venv --python 3.13 .venv-sash || exit /b 1
echo == [2/4] torch cu130 (large)
"D:\ai\lumine2-live\.venv\Scripts\python.exe" -m uv pip install --python .venv-sash\Scripts\python.exe torch==2.12.0 torchvision==0.27.0 --index-url https://mirror.sjtu.edu.cn/pytorch-wheels/cu130 || exit /b 1
echo == [3/4] sash editable (win wheels auto, flash-attn skipped)
"D:\ai\lumine2-live\.venv\Scripts\python.exe" -m uv pip install --python .venv-sash\Scripts\python.exe -e vendor\lumine2-ada-pr6\server --extra-index-url https://mirror.sjtu.edu.cn/pytorch-wheels/cu130 --index-strategy unsafe-best-match || exit /b 1
echo == [4/4] smoke
set MODEL_PATH=D:\ai\models\Lumine2-bf16
.venv-sash\Scripts\python.exe -m sash.check_install --smoke
echo SASH_SETUP_DONE
