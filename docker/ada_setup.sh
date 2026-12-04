#!/usr/bin/env bash
# Install the open Ada (SM89) port of the Lumine2 SASH server inside a CUDA 13 image.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
SERVER=/ai/lumine2-live/vendor/lumine2-ada-pr6/server
echo "== 1/4 system packages"
apt-get update -qq
apt-get install -y -qq curl git build-essential ca-certificates >/dev/null
echo "== 2/4 python 3.13 via uv"
curl -fsSL https://astral.sh/uv/install.sh | UV_INSTALL_DIR=/opt/uv sh >/dev/null
export PATH=/opt/uv:$PATH
uv python install 3.13
uv venv --python 3.13 /opt/venv
source /opt/venv/bin/activate
python -V
echo "== 3/4 torch cu130 (large download)"
uv pip install --index-url https://download.pytorch.org/whl/cu130 torch==2.12.0 torchvision==0.27.0
python -c "import torch;print('torch',torch.__version__,'cuda',torch.version.cuda,'cap',torch.cuda.get_device_capability())"
echo "== 4/4 sash editable install (compiles CUDA extensions)"
cd "$SERVER"
uv pip install --no-build-isolation -e .
echo "== smoke"
python -m sash.check_install --smoke 2>&1 | tail -30
echo "ADA_SETUP_DONE"
