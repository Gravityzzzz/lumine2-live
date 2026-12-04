"""Check upstream FP8 unpacking on the active GPU without loading weights."""
from pathlib import Path
import argparse
import sys

import torch
import triton
import triton.language as tl

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'vendor/lumine2-upstream/server'))
from sash.kernels.arch_profile import get_arch_profile
from sash.kernels.decode_dequant import _dq_e4m3_bf16

@triton.jit
def smoke(src, dst, ADA_CAST: tl.constexpr):
    i = tl.arange(0, 256)
    raw = tl.load(src + i)
    if ADA_CAST:
        out = raw.to(tl.float16).to(tl.bfloat16)
    else:
        out = _dq_e4m3_bf16(raw)
    tl.store(dst + i, out)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ada-cast", action="store_true")
    args = ap.parse_args()
    profile = get_arch_profile()
    print(profile, flush=True)
    bits = torch.arange(256, dtype=torch.int32, device='cuda').to(torch.uint8)
    raw = bits.view(torch.float8_e4m3fn)
    expected = raw.to(torch.bfloat16)
    actual = torch.empty(256, dtype=torch.bfloat16, device='cuda')
    smoke[(1,)](raw, actual, args.ada_cast)
    finite = (bits & 127) != 127
    assert torch.equal(actual[finite].view(torch.int16), expected[finite].view(torch.int16))
    print('PASS: 254 finite E4M3 codes, bit-exact BF16')


if __name__ == '__main__':
    main()
