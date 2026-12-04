#!/usr/bin/env python
"""Weight-only 量化原型压测: int8 per-channel / int4 group-wise(128), 纯 torch 算子.

背景
----
解码 (M=1) 时 cuBLAS GEMV 占 GPU 时间约 74%, 瓶颈是 HBM 带宽: 每一步都要把整套
bf16 权重读一遍, 算力基本闲置. 所以把 nn.Linear 权重压成 int8/int4, 读得少就该更快.

本脚本不加载 19 GB 主模型, 只用与 Qwen3.5 FFN 一致的合成权重形状 (out=12288,
in=4096 等), 峰值显存 < 1 GB.

实现
----
  * int8, per-channel symmetric : q int8 [N, K], scale bf16 [N]
  * int4, group-wise (G=128)    : 两个 int4 打包进一个 uint8, q uint8 [N, K/2],
                                  scale bf16 [N, K/G]
  * QuantLinear                 : 与 nn.Linear 同语义 (y = x @ W^T + b);
                                  权重每次 forward 现场反量化 (不缓存 bf16, 见结论)
  * replace_linear_with_quant   : 递归就地替换, 保留 bias / dtype / device

核心问题: 反量化什么时候做
---------------------------
  1) 每次 forward 现场反量化 -> 多一份 bf16 临时张量: 读 int8 + 写 bf16 + 读 bf16,
     总流量反而比直接读 bf16 更大. 本脚本把这条路径量出来.
  2) 缓存成 bf16 权重 -> 显存收益归零 (int8 变 2x, int4 变 4x), 等于重新实现了一遍
     bf16 基线, 没有意义.
  3) 唯一正解: 把反量化融进 GEMV kernel (triton / marlin / torch.compile 融合),
     只读压缩权重. --triton 跑一个融合 int4 GEMV 原型作为对照.

用法
----
  .venv/Scripts/python.exe tools/bench_quant.py
  .venv/Scripts/python.exe tools/bench_quant.py --breakdown --json tmp/bench_quant.json
  .venv/Scripts/python.exe tools/bench_quant.py --triton
  .venv/Scripts/python.exe tools/bench_quant.py --compile max-autotune

实测结论 (RTX 4090 48G, out=12288 in=4096, M=1, 每轮冲刷 L2, 有效带宽 860 GB/s)
--------------------------------------------------------------------------------
  bf16      96.0 MiB 常驻  0.133 ms  -> 707 GB/s, 已经贴住 HBM 带宽上限
  int8/pc   48.0 MiB 常驻  0.300 ms  -> 比 bf16 慢 2.2x
  int4/g128 24.8 MiB 常驻  0.751 ms  -> 比 bf16 慢 5.7x
  int4+融合 24.8 MiB 常驻  0.066 ms  -> 比 bf16 快 2.0x (triton 手写 GEMV, 只读 24.8 MiB)

  * eager 反量化每次 forward 都要额外写一份 bf16 权重再读回来:
      流量 = 压缩权重 + 2 x bf16 = 240 MiB (int8) / 217 MiB (int4), 反而超过
      bf16 的 96 MiB. 它的理论下限分别就有 0.273 / 0.246 ms, 永远赢不了 bf16 的
      0.133 ms —— 不是实现不够快, 是流量结构错.
  * 缓存成 bf16 权重: int8 48+96=144 MiB, int4 24.8+96=121 MiB, 都比原始
      bf16 的 96 MiB 更大, 速度也退化成 bf16 基线. 结论: 不可行, 不要缓存.
  * 唯一正解: 反量化融进 GEMV/GEMV-like kernel, 每步只读压缩权重.
  * torch.compile 在本机整体不可用 (连最小 matmul 也报
      ImportError: cannot import name 'user_lowerings' from partially initialized
      module 'torch._inductor.lowering'), 所以融合 kernel 只能手写 triton / 用
      marlin 之类现成实现, 不能指望 inductor 自动融合.
  * 精度: int8 rms 0.92%, int4/g128 rms 11.7% (对称 RTN, 随机权重; int4 若要上
      prod 建议 GPTQ/AWQ 或 group 64, 单纯 RTN 误差偏大).
"""

from __future__ import annotations

import argparse
import copy
import json
import statistics
import sys

import torch
import torch.nn as nn
import torch.nn.functional as F

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

MIB = 2 ** 20


# --------------------------------------------------------------------------- #
# 量化原语 (纯 torch)
# --------------------------------------------------------------------------- #

def pack_int4(q_int8: torch.Tensor) -> torch.Tensor:
    """[N, K] int8 (值域 -8..7) -> [N, K/2] uint8, 偶数列低 4 bit, 奇数列高 4 bit."""
    lo = q_int8[:, 0::2].to(torch.uint8) & 0x0F
    hi = q_int8[:, 1::2].to(torch.uint8) & 0x0F
    return lo | (hi << 4)


def unpack_int4(packed: torch.Tensor, K: int) -> torch.Tensor:
    """[N, K/2] uint8 -> [N, K] int8, nibble 做符号扩展后值域 -8..7."""
    lo = (packed & 0x0F).to(torch.int8)
    hi = ((packed >> 4) & 0x0F).to(torch.int8)
    lo = (lo ^ 8) - 8
    hi = (hi ^ 8) - 8
    return torch.stack((lo, hi), dim=2).reshape(packed.shape[0], K)


def quantize_int8_per_channel(w: torch.Tensor, scale_dtype=torch.bfloat16,
                              chunk: int = 2048):
    """对称 int8, 每个输出通道 (行) 一个 scale. 分块做, 避免 fp32 副本把显存顶上去."""
    N, K = w.shape
    q = torch.empty((N, K), dtype=torch.int8, device=w.device)
    scale = torch.empty((N,), dtype=torch.float32, device=w.device)
    for i in range(0, N, chunk):
        wf = w[i:i + chunk].detach().float()
        s = (wf.abs().amax(dim=1) / 127.0).clamp_min(1e-8)
        q[i:i + chunk] = torch.round(wf / s[:, None]).clamp_(-127, 127).to(torch.int8)
        scale[i:i + chunk] = s
        del wf
    return q, scale.to(scale_dtype)


def quantize_int4_groupwise(w: torch.Tensor, group_size: int = 128,
                            scale_dtype=torch.bfloat16, chunk: int = 2048):
    """对称 int4, 沿输入维每 group_size 个元素一个 scale, 两个 int4 打包成一个 uint8."""
    N, K = w.shape
    if K % group_size:
        raise ValueError(f"int4 group-wise 需要 K({K}) 是 group_size({group_size}) 的整数倍")
    if K % 2:
        raise ValueError("int4 打包需要 K 为偶数")
    ng = K // group_size
    packed = torch.empty((N, K // 2), dtype=torch.uint8, device=w.device)
    scales = torch.empty((N, ng), dtype=torch.float32, device=w.device)
    for i in range(0, N, chunk):
        wf = w[i:i + chunk].detach().float()
        g = wf.view(-1, ng, group_size)
        s = (g.abs().amax(dim=2, keepdim=True) / 7.0).clamp_min(1e-8)
        q = torch.round(g / s).clamp_(-8, 7).view(-1, K).to(torch.int8)
        packed[i:i + chunk] = pack_int4(q)
        scales[i:i + chunk] = s.squeeze(2)
        del wf, g, q
    return packed, scales.to(scale_dtype), K


def dequant_int8(q: torch.Tensor, scale: torch.Tensor, dtype=None) -> torch.Tensor:
    """int8 * bf16 -> bf16. 混合 dtype 逐元素提升, 比 to()+mul_() 少一趟全量读写
    (实测 4096x12288: 0.41 ms -> 0.21 ms)."""
    dt = dtype or scale.dtype
    return q.mul(scale.to(dt).unsqueeze(1))


def dequant_int4(packed: torch.Tensor, scales: torch.Tensor, K: int,
                 group_size: int, dtype=None) -> torch.Tensor:
    dt = dtype or scales.dtype
    N = packed.shape[0]
    ng = K // group_size
    q = unpack_int4(packed, K)  # 3 趟: and / shr / stack+xor+sub
    # 最后一次提升乘法: int8 * bf16 -> bf16, 单 kernel
    w = q.view(N, ng, group_size).mul(scales.to(dt).unsqueeze(2))
    return w.view(N, K)


# --------------------------------------------------------------------------- #
# 模块
# --------------------------------------------------------------------------- #

class QuantLinear(nn.Module):
    """权重只以 int8/int4 常驻的 nn.Linear 替身; forward 语义完全一致.

    y = x @ dequant(W)^T + b, dequant 在每次 forward 里现场做.
    """

    def __init__(self, in_features: int, out_features: int, qweight: torch.Tensor,
                 scales: torch.Tensor, bias=None, bits: int = 8,
                 group_size: int = 128):
        super().__init__()
        self.in_features = int(in_features)
        self.out_features = int(out_features)
        self.bits = int(bits)
        self.group_size = int(group_size)
        self.register_buffer("qweight", qweight)
        self.register_buffer("scales", scales)
        if bias is not None:
            self.bias = nn.Parameter(bias.detach().clone(), requires_grad=False)
        else:
            self.bias = None

    @classmethod
    def from_linear(cls, linear: nn.Module, bits: int = 8,
                    group_size: int = 128, scale_dtype=torch.bfloat16):
        w = linear.weight.detach()
        if w.ndim != 2:
            raise ValueError(f"只支持 2D 权重, 收到 {tuple(w.shape)}")
        N, K = w.shape
        if bits == 8:
            q, s = quantize_int8_per_channel(w, scale_dtype=scale_dtype)
        elif bits == 4:
            q, s, _ = quantize_int4_groupwise(w, group_size=group_size,
                                              scale_dtype=scale_dtype)
        else:
            raise ValueError(f"bits 只能是 8 或 4, 收到 {bits}")
        bias = None if linear.bias is None else linear.bias.detach().clone()
        mod = cls(K, N, q, s, bias=bias, bits=bits, group_size=group_size)
        return mod

    # --- 反量化 ---------------------------------------------------------
    def dequant_weight(self) -> torch.Tensor:
        if self.bits == 8:
            return dequant_int8(self.qweight, self.scales)
        return dequant_int4(self.qweight, self.scales, self.in_features,
                            self.group_size)

    @property
    def weight(self) -> torch.Tensor:
        """兼容会读 module.weight 的外部代码; 注意这会实例化完整 bf16 权重."""
        return self.dequant_weight()

    @property
    def compute_dtype(self) -> torch.dtype:
        return self.scales.dtype

    def quant_bytes(self) -> int:
        n = self.qweight.numel() * self.qweight.element_size()
        n += self.scales.numel() * self.scales.element_size()
        if self.bias is not None:
            n += self.bias.numel() * self.bias.element_size()
        return n

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        w = self.dequant_weight()
        if x.dtype != w.dtype:
            x = x.to(w.dtype)
        return F.linear(x, w, self.bias)

    def extra_repr(self) -> str:
        return (f"in_features={self.in_features}, out_features={self.out_features}, "
                f"bits={self.bits}, group_size={self.group_size}, "
                f"bias={self.bias is not None}")


def replace_linear_with_quant(model: nn.Module, bits: int = 8,
                              group_size: int = 128,
                              skip: tuple = ("lm_head",),
                              verbose: bool = True):
    """就地递归替换 nn.Linear -> QuantLinear, 保留 bias/device/dtype, 返回同一个 model.

    skip: 按叶子名跳过的模块 (lm_head 通常与 embedding 共享权重, 且对精度最敏感).
    """
    if bits not in (8, 4):
        raise ValueError(f"bits 只能是 8 或 4, 收到 {bits}")

    stats = {"replaced": 0, "skipped": 0, "orig_bytes": 0, "quant_bytes": 0,
             "names": []}

    def _walk(module: nn.Module, prefix: str):
        for name, child in list(module.named_children()):
            full = f"{prefix}.{name}" if prefix else name
            if isinstance(child, nn.Linear):
                if name in skip:
                    stats["skipped"] += 1
                    if verbose:
                        print(f"  skip  {full}  {tuple(child.weight.shape)}")
                    continue
                w = child.weight
                stats["orig_bytes"] += w.numel() * w.element_size()
                ql = QuantLinear.from_linear(child, bits=bits, group_size=group_size)
                stats["quant_bytes"] += ql.quant_bytes()
                stats["replaced"] += 1
                stats["names"].append(full)
                if verbose:
                    print(f"  quant {full}  {tuple(w.shape)}  "
                          f"{w.numel() * w.element_size() / MIB:.2f} MiB -> "
                          f"{ql.quant_bytes() / MIB:.2f} MiB")
                setattr(module, name, ql)
                del child, w
            elif len(list(child.children())) > 0:
                _walk(child, full)

    _walk(model, "")
    if verbose:
        saved = stats["orig_bytes"] - stats["quant_bytes"]
        print(f"[replace] bits={bits} group={group_size} replaced={stats['replaced']} "
              f"skipped={stats['skipped']} "
              f"{stats['orig_bytes'] / MIB:.1f} MiB -> {stats['quant_bytes'] / MIB:.1f} MiB "
              f"(省 {saved / MIB:.1f} MiB, {100.0 * saved / max(stats['orig_bytes'], 1):.1f}%)")
    model._quant_stats = stats
    return model


# --------------------------------------------------------------------------- #
# 计时 / 显存
# --------------------------------------------------------------------------- #

_L2_FLUSH = None


def l2_flush():
    """两轮计时之间把 L2 (72 MiB) 刷掉.

    否则重复跑同一个 matmul 会被 L2 喂饱: int4 权重只有 24.8 MiB, 完全装得下,
    测出来会明显偏乐观, 而真实解码时每层权重只用一次.
    """
    global _L2_FLUSH
    if _L2_FLUSH is None:
        _L2_FLUSH = torch.empty(144 * MIB, dtype=torch.uint8, device="cuda")
    _L2_FLUSH.zero_()


def bench_ms(fn, warmup: int = 10, iters: int = 30, flush: bool = False):
    for _ in range(warmup):
        fn()
    torch.cuda.synchronize()
    starts = [torch.cuda.Event(enable_timing=True) for _ in range(iters)]
    ends = [torch.cuda.Event(enable_timing=True) for _ in range(iters)]
    for i in range(iters):
        if flush:
            l2_flush()
        starts[i].record()
        fn()
        ends[i].record()
    torch.cuda.synchronize()
    ts = sorted(s.elapsed_time(e) for s, e in zip(starts, ends))
    med = statistics.median(ts)
    p90 = ts[min(len(ts) - 1, int(0.9 * (len(ts) - 1)))]
    return med, p90, ts[0]


def peak_delta_mb(fn) -> float:
    torch.cuda.synchronize()
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats()
    base = torch.cuda.memory_allocated()
    fn()
    torch.cuda.synchronize()
    peak = torch.cuda.max_memory_allocated()
    return (peak - base) / MIB


def effective_bw_gbs(mb: int = 128, iters: int = 20):
    """卡内拷贝测有效带宽: 读 mb + 写 mb."""
    n = mb * MIB // 2
    a = torch.empty(n, dtype=torch.bfloat16, device="cuda").normal_()
    b = torch.empty_like(a)
    med, _, _ = bench_ms(lambda: b.copy_(a), warmup=5, iters=iters)
    del a, b
    return (2 * mb / 1024.0) / (med / 1e3), med


def rel_errors(out: torch.Tensor, ref: torch.Tensor):
    d = out.float() - ref.float()
    den = ref.float().pow(2).mean().sqrt().item() + 1e-12
    rms = 100.0 * d.pow(2).mean().sqrt().item() / den
    mx = 100.0 * d.abs().max().item() / (ref.float().abs().max().item() + 1e-12)
    return rms, mx


# --------------------------------------------------------------------------- #
# 单形状压测
# --------------------------------------------------------------------------- #

def measure(label, forward, ref, resident_mb, ideal_read_mb, args,
            dequant_fn=None, gemm_fn=None):
    out = forward()
    rms, mx = rel_errors(out, ref)
    del out
    med, p90, mn = bench_ms(forward, args.warmup, args.iters, flush=args.flush_l2)
    peak = peak_delta_mb(forward)
    row = {
        "variant": label,
        "shape": args._shape_tag,
        "M": args._m,
        "resident_MB": round(resident_mb, 2),
        "ideal_read_MB": round(ideal_read_mb, 2),
        "step_ms": round(med, 4),
        "p90_ms": round(p90, 4),
        "min_ms": round(mn, 4),
        "peak_tmp_MB": round(peak, 2),
        "ideal_GBs": round((ideal_read_mb / 1024.0) / (med / 1e3), 1),
        "rms_err_pct": round(rms, 3),
        "max_err_pct": round(mx, 3),
    }
    if args.breakdown and dequant_fn is not None:
        row["dequant_ms"] = round(bench_ms(dequant_fn, 3, 7, flush=args.flush_l2)[0], 4)
    if args.breakdown and gemm_fn is not None:
        row["gemm_ms"] = round(bench_ms(gemm_fn, 3, 7, flush=args.flush_l2)[0], 4)
    return row


def bench_shape(out_f: int, in_f: int, M: int, args, bw_gbs: float):
    tag = f"{out_f}x{in_f}"
    args._shape_tag = tag
    args._m = M
    print(f"\n=== shape out={out_f} in={in_f}  M={M} "
          f"(权重 {out_f * in_f * 2 / MIB:.1f} MiB bf16) ===")

    torch.manual_seed(1234)
    x = torch.randn(M, in_f, device="cuda", dtype=torch.bfloat16)
    w = torch.randn(out_f, in_f, device="cuda", dtype=torch.bfloat16) * 0.02
    ref = (x.float() @ w.float().t()).contiguous()

    lin = nn.Linear(in_f, out_f, bias=False, device="cuda", dtype=torch.bfloat16)
    lin.weight.requires_grad_(False)
    with torch.no_grad():
        lin.weight.copy_(w)
    del w

    rows = []

    # ---- bf16 基线 ----
    wb = lin.weight
    rows.append(measure(
        "bf16", lambda: F.linear(x, wb, None), ref,
        resident_mb=out_f * in_f * 2 / MIB,
        ideal_read_mb=out_f * in_f * 2 / MIB,
        args=args))

    for bits in (8, 4):
        label = "int8/pc" if bits == 8 else f"int4/g{args.group_size}"
        ql = QuantLinear.from_linear(lin, bits=bits, group_size=args.group_size)
        ql = ql.to("cuda")
        quant_mb = ql.quant_bytes() / MIB
        wc = ql.dequant_weight()
        fwd = (lambda: ql(x))
        if args.compile:
            try:
                compiled = torch.compile(ql.forward, mode=args.compile, fullgraph=False)
                compiled(x)
                torch.cuda.synchronize()
                fwd = (lambda: compiled(x))
                label = label + "+compiled"
            except Exception as e:  # noqa: BLE001
                print(f"  [compile] {bits}bit 失败, 回退 eager: "
                      f"{type(e).__name__}: {str(e)[:160]}")
        rows.append(measure(
            label, fwd, ref,
            resident_mb=quant_mb,
            ideal_read_mb=quant_mb,
            args=args,
            dequant_fn=ql.dequant_weight,
            gemm_fn=(lambda: F.linear(x, wc, None))))
        del ql, wc

    # ---- 融合 kernel 对照 (非 torch 原生, 只用来证明"融合才快") ----
    if args.triton and M == 1:
        try:
            ql4 = QuantLinear.from_linear(lin, bits=4, group_size=args.group_size)
            run = make_triton_int4_gemv(ql4, in_f, args.group_size)
            y = run(x)
            rms, mx = rel_errors(y, ref)
            med, p90, mn = bench_ms((lambda: run(x)), args.warmup, args.iters,
                                  flush=args.flush_l2)
            rows.append({
                "variant": f"int4/g{args.group_size}+fused(triton)",
                "shape": tag, "M": M,
                "resident_MB": round(ql4.quant_bytes() / MIB, 2),
                "ideal_read_MB": round(ql4.quant_bytes() / MIB, 2),
                "step_ms": round(med, 4), "p90_ms": round(p90, 4),
                "min_ms": round(mn, 4),
                "peak_tmp_MB": round(peak_delta_mb((lambda: run(x))), 2),
                "ideal_GBs": round((ql4.quant_bytes() / MIB / 1024.0) / (med / 1e3), 1),
                "rms_err_pct": round(rms, 3), "max_err_pct": round(mx, 3),
            })
            del ql4
        except Exception as e:  # noqa: BLE001
            print(f"  [triton] 融合 GEMV 不可用, 跳过: {type(e).__name__}: {str(e)[:200]}")

    for r in rows:
        r["bf16_MB"] = round(out_f * in_f * 2 / MIB, 2)
    del x, ref, lin, wb
    torch.cuda.empty_cache()
    return rows


def make_triton_int4_gemv(ql, K: int, group_size: int):
    """int4 group-wise 的融合 GEMV 原型: 反量化在寄存器里做, 只读打包权重.

    只支持 M=1 (解码). 这不是 torch 原生实现, 仅用于量化"融合方案"能到多少.
    """
    import triton
    import triton.language as tl

    packed = ql.qweight
    scales = ql.scales
    NG = K // group_size
    BN, warps = 8, 4

    @triton.jit
    def _kernel(q_ptr, s_ptr, x_ptr, y_ptr, N,
                K: tl.constexpr, NG: tl.constexpr, GS: tl.constexpr,
                BN: tl.constexpr):
        pid = tl.program_id(0)
        rows = pid * BN + tl.arange(0, BN)
        mask_n = rows < N
        acc = tl.zeros((BN,), tl.float32)
        for g in range(0, NG):
            k0 = g * GS
            pk = tl.load(q_ptr + rows[:, None] * (K // 2) + (k0 // 2)
                         + tl.arange(0, GS // 2)[None, :],
                         mask=mask_n[:, None], other=0)
            b = pk.to(tl.int32)
            lo = ((b & 0xF) ^ 8) - 8
            hi = (((b >> 4) & 0xF) ^ 8) - 8
            vals = tl.interleave(lo, hi).to(tl.float32)
            xv = tl.load(x_ptr + k0 + tl.arange(0, GS)).to(tl.float32)
            sc = tl.load(s_ptr + rows * NG + g, mask=mask_n, other=1.0)
            acc += tl.sum(vals * xv[None, :], axis=1) * sc.to(tl.float32)
        tl.store(y_ptr + rows, acc.to(tl.bfloat16), mask=mask_n)

    def run(x: torch.Tensor) -> torch.Tensor:
        N = packed.shape[0]
        y = torch.empty((N,), dtype=torch.bfloat16, device=x.device)
        _kernel[(triton.cdiv(N, BN),)](packed, scales, x.reshape(-1).contiguous(), y,
                                       N, K, NG, group_size, BN, num_warps=warps)
        return y.unsqueeze(0)

    return run


# --------------------------------------------------------------------------- #
# 自检: 微型模型上验证 replace 的语义与数值误差
# --------------------------------------------------------------------------- #

class _Tiny(nn.Module):
    def __init__(self):
        super().__init__()
        self.up = nn.Linear(1024, 512)
        self.rest = nn.Sequential(nn.Linear(512, 256), nn.Linear(256, 32))
        self.lm_head = nn.Linear(32, 16, bias=False)

    def forward(self, x):
        return self.lm_head(self.rest(self.up(x)))


def run_self_test(k):
    print("[self-test] 微型模型 replace / 语义 / 误差")
    torch.manual_seed(0)
    model = _Tiny().to("cuda", dtype=torch.bfloat16)
    x = torch.randn(2, 1024, device="cuda", dtype=torch.bfloat16)
    ref = model(x).float()

    ok = True
    for bits in (8, 4):
        m2 = copy.deepcopy(model)
        replace_linear_with_quant(m2, bits=bits, group_size=128, verbose=False)
        n_q = sum(isinstance(mod, QuantLinear) for mod in m2.modules())
        n_l = sum(isinstance(mod, nn.Linear) for mod in m2.modules())
        out = m2(x)
        rms, mx = rel_errors(out, ref)
        same_bias = torch.equal(m2.up.bias.detach(), model.up.bias.detach())
        good = (n_q == 3 and n_l == 1 and rms < (2.0 if bits == 8 else 15.0)
                and same_bias and out.shape == ref.shape)
        ok = ok and good
        print(f"  bits={bits}: QuantLinear={n_q} 剩余Linear={n_l} "
              f"rms={rms:.2f}% max={mx:.2f}% bias保持={same_bias} -> "
              f"{'OK' if good else 'FAIL'}")
        del m2
    del model
    torch.cuda.empty_cache()
    if not ok:
        raise SystemExit("self-test 失败")
    print("[self-test] 通过\n")


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #

def print_table(rows):
    head = ("variant", "M", "res_MB", "read_MB", "step_ms", "p90_ms",
            "tmp_MB", "ideal_GBs", "rms%", "max%")
    fmt = ("{:<24}{:>3}{:>10}{:>10}{:>10}{:>9}{:>9}{:>11}{:>8}{:>8}")
    print(fmt.format(*head))
    for r in rows:
        print(fmt.format(
            r["variant"], r["M"],
            f'{r["resident_MB"]:.1f}', f'{r["ideal_read_MB"]:.1f}',
            f'{r["step_ms"]:.3f}', f'{r["p90_ms"]:.3f}',
            f'{r["peak_tmp_MB"]:.1f}', f'{r["ideal_GBs"]:.0f}',
            f'{r["rms_err_pct"]:.2f}', f'{r["max_err_pct"]:.2f}'))
        if "dequant_ms" in r or "gemm_ms" in r:
            print(f'{"":24}   -> dequant {r.get("dequant_ms", float("nan")):.3f} ms'
                  f' + gemm {r.get("gemm_ms", float("nan")):.3f} ms')


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="weight-only 量化原型压测")
    p.add_argument("--shapes", default="12288x4096,4096x12288",
                   help="out x in, 逗号分隔")
    p.add_argument("--ms", default="1", help="batch/seq (解码用 1), 逗号分隔")
    p.add_argument("--group-size", type=int, default=128)
    p.add_argument("--iters", type=int, default=30)
    p.add_argument("--warmup", type=int, default=10)
    p.add_argument("--breakdown", action="store_true",
                   help="额外拆分 dequant / gemm 耗时")
    p.add_argument("--compile", default=None,
                   help="torch.compile mode, 如 max-autotune / reduce-overhead")
    p.add_argument("--triton", action="store_true", help="跑融合 int4 GEMV 对照")
    p.add_argument("--json", default=None, help="结果写到哪里")
    p.add_argument("--no-self-test", action="store_true")
    p.add_argument("--no-flush-l2", action="store_true",
                   help="关掉每轮之间的 L2 冲刷 (默认开, 更接近真实解码)")
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    if not torch.cuda.is_available():
        print("CUDA 不可用")
        return 1
    torch.set_grad_enabled(False)
    torch.manual_seed(0)
    args.flush_l2 = not args.no_flush_l2

    prop = torch.cuda.get_device_properties(0)
    print(f"torch {torch.__version__}  {prop.name}  {prop.total_memory / 2 ** 30:.1f} GiB  "
          f"L2 {prop.L2_cache_size / MIB:.0f} MiB")

    if not args.no_self_test:
        run_self_test(prop)

    bw_gbs, copy_ms = effective_bw_gbs()
    print(f"[bw] 128 MiB 卡内拷贝往返 {copy_ms:.3f} ms -> 有效带宽 {bw_gbs:.0f} GB/s")

    results = []
    for spec in args.shapes.split(","):
        out_f, in_f = (int(v) for v in spec.strip().lower().split("x"))
        for M in (int(v) for v in args.ms.split(",")):
            rows = bench_shape(out_f, in_f, M, args, bw_gbs)
            print_table(rows)
            # 融合方案的理论下限: 只读压缩权重
            for r in rows:
                floor_ms = (r["ideal_read_MB"] / 1024.0) / bw_gbs * 1e3
                eager_mb = r["ideal_read_MB"] + 2 * r["bf16_MB"]
                eager_ms = (eager_mb / 1024.0) / bw_gbs * 1e3
                print(f'   {r["variant"]:<28} 融合 {r["ideal_read_MB"]:.1f} MiB '
                      f'(>={floor_ms:.3f} ms) | '
                      f'eager 反量化下限 {eager_mb:.1f} MiB (>={eager_ms:.3f} ms)')
            results.extend(rows)

    payload = {
        "torch": torch.__version__,
        "device": prop.name,
        "copy_bw_gbs": round(bw_gbs, 1),
        "results": results,
    }
    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        print(f"\n[json] -> {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
