#!/usr/bin/env python
"""Unfuse merged GGUF tensors so older llama.cpp builds can load them.

Newer converters emit *fused* GGUF tensors:

  blk.N.attn_qkv_gate.weight   [n_embd, n_qkv + n_z]      (q,k,v then z gate)
  blk.N.ssm_beta_alpha.weight  [n_embd, 2 * n_v_heads]    (beta then alpha)

Current llama.cpp falls back to the classic separate tensors when the fused ones
are absent, but older builds only know the separate ones.

Both fusions concatenate whole rows along dim 1, so a fused tensor is two
contiguous byte ranges. This tool rewrites only the GGUF header (the tensor
index) and re-points the new entries into the same data blob: no tensor data is
decoded, dequantised or held in RAM.

Usage:
    python tools/gguf_unfuse.py IN.gguf OUT.gguf [--check]
"""

from __future__ import annotations

import os
import struct
import sys
from dataclasses import dataclass

GGUF_MAGIC = 0x46554747  # "GGUF"
GGUF_VERSION = 3
DEFAULT_ALIGNMENT = 32
COPY_BUFFER = 16 * 1024 * 1024

(UINT8, INT8, UINT16, INT16, UINT32, INT32, FLOAT32, BOOL, STRING, ARRAY,
 UINT64, INT64, FLOAT64) = range(13)

_SCALAR_SIZE = {UINT8: 1, INT8: 1, UINT16: 2, INT16: 2, UINT32: 4, INT32: 4,
                FLOAT32: 4, BOOL: 1, UINT64: 8, INT64: 8, FLOAT64: 8}

# ggml_type -> (bytes per block, elements per block)
_TYPE_LAYOUT = {
    0: (4, 1), 1: (2, 1), 2: (18, 32), 3: (20, 32), 6: (22, 32), 7: (24, 32),
    8: (34, 32), 9: (36, 32), 10: (84, 256), 11: (110, 256), 12: (144, 256),
    13: (176, 256), 14: (210, 256), 15: (292, 256), 16: (66, 256),
    17: (74, 256), 18: (98, 256), 19: (50, 256), 20: (18, 32), 21: (110, 256),
    22: (82, 256), 23: (136, 256), 24: (1, 1), 25: (2, 1), 26: (4, 1),
    27: (8, 1), 28: (8, 1), 29: (56, 256), 30: (2, 1), 34: (54, 256),
    35: (66, 256), 36: (17, 32),
}

FUSED_SUFFIXES = {
    "attn_qkv_gate": ("attn_qkv", "attn_gate"),
    "ssm_beta_alpha": ("ssm_beta", "ssm_alpha"),
}


@dataclass
class TensorInfo:
    name: str
    ne: list
    ggml_type: int
    offset: int


class Reader:
    def __init__(self, fh):
        self.fh = fh

    def read(self, n):
        b = self.fh.read(n)
        if len(b) != n:
            raise SystemExit("unexpected EOF in header")
        return b

    def u32(self):
        return struct.unpack("<I", self.read(4))[0]

    def u64(self):
        return struct.unpack("<Q", self.read(8))[0]

    def string(self):
        return self.read(self.u64()).decode("utf-8")


def read_header(fh):
    if struct.unpack("<I", fh.read(4))[0] != GGUF_MAGIC:
        raise SystemExit("not a GGUF file")
    version = struct.unpack("<I", fh.read(4))[0]
    if version != GGUF_VERSION:
        raise SystemExit(f"unsupported GGUF version {version}")
    r = Reader(fh)
    n_tensors = r.u64()
    n_kv = r.u64()

    kv_start = fh.tell()
    alignment = DEFAULT_ALIGNMENT
    for _ in range(n_kv):
        key = r.string()
        vtype = r.u32()
        if vtype == STRING:
            val = r.string()
            if key == "general.alignment":
                alignment = int(val)
        elif vtype == ARRAY:
            elem = r.u32()
            count = r.u64()
            if elem == STRING:
                for _ in range(count):
                    r.string()
            elif elem in _SCALAR_SIZE:
                fh.seek(count * _SCALAR_SIZE[elem], 1)
            else:
                raise SystemExit(f"array element type {elem} unsupported")
        elif vtype in _SCALAR_SIZE:
            fh.seek(_SCALAR_SIZE[vtype], 1)
        else:
            raise SystemExit(f"metadata type {vtype} unsupported")
    kv_end = fh.tell()
    fh.seek(kv_start)
    kv_raw = fh.read(kv_end - kv_start)

    tensors = []
    for _ in range(n_tensors):
        name = r.string()
        n_dims = r.u32()
        ne = [r.u64() for _ in range(n_dims)]
        ggml_type = r.u32()
        offset = r.u64()
        tensors.append(TensorInfo(name, ne, ggml_type, offset))

    data_start = (fh.tell() + alignment - 1) // alignment * alignment
    return kv_raw, n_kv, tensors, alignment, data_start


def row_bytes(ggml_type, ne0):

    block_bytes, block_elems = _TYPE_LAYOUT[ggml_type]
    if ne0 % block_elems:
        raise SystemExit(f"ne0={ne0} not divisible by {block_elems}")
    return (ne0 // block_elems) * block_bytes


def tensor_bytes(t):
    total = row_bytes(t.ggml_type, t.ne[0])
    for d in t.ne[1:]:
        total *= d
    return total


def plan_splits(tensors):
    """Return {name: rows_in_first_half} for every fused tensor."""
    by_name = {t.name: t for t in tensors}
    plans = {}
    for t in tensors:
        if not t.name.endswith(".weight"):
            continue
        base = t.name[: -len(".weight")]
        layer, _, leaf = base.rpartition(".")
        if leaf not in FUSED_SUFFIXES:
            continue
        if leaf == "attn_qkv_gate":
            out = by_name.get(f"{layer}.ssm_out.weight")
            if out is None:
                raise SystemExit(f"{t.name}: cannot find {layer}.ssm_out.weight")
            value_dim = out.ne[0]
            rows = t.ne[1] - value_dim
            if rows <= 0:
                raise SystemExit(f"{t.name}: ne1={t.ne[1]} <= value_dim={value_dim}")
            plans[t.name] = (rows, f"{layer}.attn_qkv.weight", f"{layer}.attn_gate.weight")
        else:  # ssm_beta_alpha
            if t.ne[1] % 2:
                raise SystemExit(f"{t.name}: odd ne1={t.ne[1]}")
            rows = t.ne[1] // 2
            plans[t.name] = (rows, f"{layer}.ssm_beta.weight", f"{layer}.ssm_alpha.weight")
    return plans


def build_layout(tensors, plans, alignment, data_start):
    """Lay out new tensors and their source byte ranges."""
    ordered = sorted(tensors, key=lambda t: t.offset)
    if ordered and ordered[0].offset != 0:
        raise SystemExit("first tensor does not start at data offset 0")

    infos = []
    pieces = []          # (src_abs_offset, length, pad_after)
    pending = 0
    for t in ordered:
        size = tensor_bytes(t)
        if t.name in plans:
            rows, name_a, name_b = plans[t.name]
            row = row_bytes(t.ggml_type, t.ne[0])
            cut = row * rows
            infos.append(TensorInfo(name_a, [t.ne[0], rows], t.ggml_type, pending))
            pad_a = (-(pending + cut)) % alignment
            pieces.append((data_start + t.offset, cut, pad_a))
            pending += cut + pad_a

            infos.append(TensorInfo(name_b, [t.ne[0], t.ne[1] - rows], t.ggml_type, pending))
            rest = size - cut
            pad_b = (-(pending + rest)) % alignment
            pieces.append((data_start + t.offset + cut, rest, pad_b))
            pending += rest + pad_b
        else:
            infos.append(TensorInfo(t.name, t.ne, t.ggml_type, pending))
            pad = (-(pending + size)) % alignment
            pieces.append((data_start + t.offset, size, pad))
            pending += size + pad
    return infos, pieces, pending


def serialize_header(kv_raw, n_kv, infos, alignment):
    head = bytearray()
    head += struct.pack("<I", GGUF_MAGIC)
    head += struct.pack("<I", GGUF_VERSION)
    head += struct.pack("<Q", len(infos))
    head += struct.pack("<Q", n_kv)
    head += kv_raw
    for t in infos:
        name = t.name.encode("utf-8")
        head += struct.pack("<Q", len(name))
        head += name
        head += struct.pack("<I", len(t.ne))
        for d in t.ne:
            head += struct.pack("<Q", d)
        head += struct.pack("<I", t.ggml_type)
        head += struct.pack("<Q", t.offset)
    pad = (alignment - len(head) % alignment) % alignment
    head += b"\x00" * pad
    return bytes(head)


def copy_region(dst, src, offset, length):
    src.seek(offset)
    remaining = length
    while remaining:
        chunk = src.read(min(COPY_BUFFER, remaining))
        if not chunk:
            raise SystemExit(f"unexpected EOF at {offset}")
        dst.write(chunk)
        remaining -= len(chunk)


def parse_kv(buf):
    """Yield (key, value_type, value_offset) for the raw kv section."""
    pos = 0

    def u32(at):
        return struct.unpack_from("<I", buf, at)[0]

    def u64(at):
        return struct.unpack_from("<Q", buf, at)[0]

    while pos < len(buf):
        key_len = u64(pos)
        pos += 8
        key = buf[pos:pos + key_len].decode("utf-8")
        pos += key_len
        vtype = u32(pos)
        pos += 4
        if vtype == STRING:
            slen = u64(pos)
            yield key, vtype, pos
            pos += 8 + slen
        elif vtype == ARRAY:
            elem = u32(pos)
            count = u64(pos + 4)
            pos += 12
            if elem == STRING:
                for _ in range(count):
                    slen = u64(pos)
                    pos += 8 + slen
            else:
                pos += count * _SCALAR_SIZE[elem]
        else:
            yield key, vtype, pos
            pos += _SCALAR_SIZE[vtype]


def patch_kv_u32(kv_raw, updates):
    """Overwrite integer metadata values in place (same width, no resize)."""
    buf = bytearray(kv_raw)
    applied = {}
    for key, vtype, off in parse_kv(kv_raw):
        if key in updates:
            if vtype == UINT32:
                struct.pack_into("<I", buf, off, updates[key])
            elif vtype == UINT64:
                struct.pack_into("<Q", buf, off, updates[key])
            elif vtype == INT32:
                struct.pack_into("<i", buf, off, updates[key])
            else:
                raise SystemExit(f"{key}: cannot patch metadata type {vtype}")
            applied[key] = updates[key]
    missing = set(updates) - set(applied)
    if missing:
        raise SystemExit(f"metadata keys not found: {sorted(missing)}")
    return bytes(buf)


def drop_layer(tensors, layer: int):
    prefix = f"blk.{layer}."
    kept = [t for t in tensors if not t.name.startswith(prefix)]
    dropped = len(tensors) - len(kept)
    if dropped == 0:
        raise SystemExit(f"nothing to drop for layer {layer}")
    return kept, dropped


def main(argv):
    if len(argv) < 3:
        raise SystemExit(__doc__)
    src_path, dst_path = argv[1], argv[2]
    check_only = "--check" in argv[3:]
    drop = None
    block_count = None
    for arg in argv[3:]:
        if arg.startswith("--drop-layer="):
            drop = int(arg.split("=", 1)[1])
        elif arg.startswith("--block-count="):
            block_count = int(arg.split("=", 1)[1])

    with open(src_path, "rb") as src:
        kv_raw, n_kv, tensors, alignment, data_start = read_header(src)
        updates = {}
        if drop is not None:
            tensors, dropped = drop_layer(tensors, drop)
            print(f"dropped       : {dropped} tensors from blk.{drop}")
        if block_count is not None:
            updates["qwen35.nextn_predict_layers"] = 0
            updates["qwen35.block_count"] = block_count
        if updates:
            kv_raw = patch_kv_u32(kv_raw, updates)
            print(f"metadata      : {updates}")
        plans = plan_splits(tensors)
        infos, pieces, payload = build_layout(tensors, plans, alignment, data_start)
        print(f"source        : {src_path}")
        print(f"tensors       : {len(tensors)} -> {len(infos)}")
        print(f"fused split   : {len(plans)}")
        for name, (rows, a, b) in sorted(plans.items())[:4]:
            print(f"    {name} -> {a} ({rows} rows) + {b}")
        if len(plans) > 4:
            print(f"    ... {len(plans) - 4} more")
        print(f"alignment     : {alignment}")
        print(f"payload bytes : {payload:,}")

        head = serialize_header(kv_raw, n_kv, infos, alignment)
        print(f"header bytes  : {len(head):,} (was {data_start:,})")

        data_size = os.path.getsize(src_path) - data_start
        expected = sum(length for _, length, _ in pieces)
        if expected > data_size:
            raise SystemExit(f"payload overruns file: planned {expected:,} vs data {data_size:,}")
        if expected < data_size:
            print(f"skipped bytes : {data_size - expected:,} (dropped layer tails)")

        if check_only:
            print("check only, nothing written")
            return

        with open(dst_path, "wb") as dst:
            dst.write(head)
            for i, (offset, length, pad) in enumerate(pieces, 1):
                copy_region(dst, src, offset, length)
                if pad:
                    dst.write(b"\x00" * pad)
                if i % 100 == 0:
                    print(f"\rcopied {i}/{len(pieces)} tensors", end="", flush=True)
            print(f"\rcopied {len(pieces)}/{len(pieces)} tensors")
    print(f"written       : {dst_path} ({os.path.getsize(dst_path):,} bytes)")


if __name__ == "__main__":
    main(sys.argv)
