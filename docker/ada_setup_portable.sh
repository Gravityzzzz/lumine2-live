#!/usr/bin/env bash
# SASH on Ada SM89 uses the portable attention backend: no flash-attn, no causal-conv1d build.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
export PATH=/opt/uv:$PATH
SERVER=/ai/lumine2-live/vendor/lumine2-ada-pr6/server
source /opt/venv/bin/activate
echo "== deps (portable path)"
uv pip install psutil
uv pip install \
  "transformers==5.14.1" "tokenizers==0.22.2" "flash-linear-attention==0.5.0" "fla-core==0.5.0" \
  "safetensors==0.8.0" "Pillow==12.2.0" "numpy==2.4.6" "fastapi==0.136.3" "uvicorn==0.49.0" \
  "huggingface-hub==1.24.0" "einops==0.8.2" "orjson==3.11.9" "apache-tvm-ffi==0.1.15.post2" \
  "packaging==26.2" "cuda-bindings==13.3.1"
echo "== editable install without flash-attn/causal-conv1d"
cd "$SERVER"
uv pip install --no-build-isolation --no-deps -e .
echo "== smoke"
ATTENTION_BACKEND=portable python -m sash.check_install --smoke 2>&1 | tail -40
echo "ADA_SETUP_DONE"
