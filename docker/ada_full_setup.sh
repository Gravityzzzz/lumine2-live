#!/usr/bin/env bash
# Full SASH-on-Ada(SM89) install, portable backend. Runs inside the persistent CUDA 13 container.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
SERVER=/ai/lumine2-live/vendor/lumine2-ada-pr6/server
echo "== 1/5 base packages"
apt-get update -qq
apt-get install -y -qq curl git build-essential ca-certificates >/dev/null
echo "== 2/5 python 3.13 (uv)"
curl -fsSL https://astral.sh/uv/install.sh | UV_INSTALL_DIR=/opt/uv sh >/dev/null
export PATH=/opt/uv:$PATH
uv python install 3.13
[ -d /opt/venv ] || uv venv --python 3.13 /opt/venv
source /opt/venv/bin/activate
python -V
echo "== 3/5 torch cu130"
uv pip install --index-url https://download.pytorch.org/whl/cu130 torch==2.12.0 torchvision==0.27.0
echo "== 4/5 sash deps (portable path: no flash-attn, no causal-conv1d)"
uv pip install psutil
uv pip install "transformers==5.14.1" "tokenizers==0.22.2" "flash-linear-attention==0.5.0" "fla-core==0.5.0" "safetensors==0.8.0" "Pillow==12.2.0" "numpy==2.4.6" "fastapi==0.136.3" "uvicorn==0.49.0" "huggingface-hub==1.24.0" "einops==0.8.2" "orjson==3.11.9" "apache-tvm-ffi==0.1.15.post2" "packaging==26.2" "cuda-bindings==13.3.1"
cd "$SERVER"
uv pip install --no-build-isolation --no-deps -e .
echo "== 5/5 smoke"
ATTENTION_BACKEND=portable python -m sash.check_install --smoke 2>&1 | tail -45
echo "ADA_SETUP_DONE"
