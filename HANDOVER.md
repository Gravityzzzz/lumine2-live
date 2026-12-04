# 交接工单：Lumine2 实时直播套件

> 交接时间：2026-12-04 07:5x（Asia/Shanghai）
> 目标机器：Windows 11 + RTX 4090 48 GB（Ada，sm_89）
> 项目根目录：`D:/ai/lumine2-live`

---

## ⚠️ §A 接手必读：2026-12-04 夜间总览（上下文压缩前落盘）

> 本节覆盖 §0–§18 的旧结论。旧章节保留作过程记录，**冲突时以本节为准**。

### A.1 一句话现状

**引擎已从 llama.cpp 换成官方 SASH（PR#6 portable 路径），在 RTX 4090 上跑通实机；三个致命 bug 已修（鼠标点击从未生效、看不到光标、settle 固定等待）；当前真实游戏单步 ~204–313 ms，服务端 ~160 ms，已追平参考图 4080 的 141 ms 量级。**

### A.2 怎么跑起来（三条命令）

```bat
:: 1) 服务端（约 60-170s 完成 FP8 量化后 ready）
cd /d D:/ai/lumine2-live/vendor/lumine2-ada-pr6/server
set MODEL_PATH=D:/ai/models/Lumine2-bf16
set TRITON_CACHE_DIR=D:/ai/.cache/triton
D:/ai/lumine2-live/.venv-sash/Scripts/python.exe -m sash.server --port 8000 ^
  --reasoning --reasoning-history-rounds 15 --force-thinking-steps 120 --idle-reset-secs 3600 ^
  --log-file D:/ai/lumine2-live/tmp/sash_8000_live2.jsonl

:: 2) 客户端（必须用 .venv，不是系统 python）
cd /d D:/ai/lumine2-live
.venv\Scripts\python.exe -m live.main

:: 3) 游戏窗口必须在**前台**，否则 agent 报 game window not focused 且步进=0
powershell -NoProfile -ExecutionPolicy Bypass -File tmp\force_fg.ps1
```

- 配置：`config.json` → `model.backend="sash"`、`model.url="http://127.0.0.1:8000"`、`loop.settle_ms=5`、`capture.input_width=896`
- 覆盖层 <http://127.0.0.1:8766/>；`Ctrl+F12` 急停

### A.3 今晚修掉的三个致命 bug（都有实证）

| # | Bug | 位置 | 影响 | 修法 |
|---|---|---|---|---|
| 1 | **鼠标点击从未真正发出** | `live/agent.py::_apply_keys` | `set_key('LMB')` 查 `KEYBOARD_MAPPING` 返回 False（已实证），整晚所有点击都是空操作；模型说「点了没反应」是真的 | 新增 `_press()`：`LMB/RMB/MMB` 走 `set_mouse_button('left'/'right'/'middle')`；`_apply_keys` 与 `_release_all` 都改走它 |
| 2 | **模型看不见鼠标指针** | `live/capture.py:146` | `cursor_capture=False`，模型不知光标在哪，无法瞄准/拖动 | 改 `cursor_capture=True`（与官方 `game_env.py:152` 一致） |
| 3 | **固定等待 60 ms** | `config.json::loop.settle_ms` | 每步白等 60 ms | 改 5 ms，让下一轮推理与 198 ms 的动作重叠 |

验证：修 #1#2 后，模型第一次成功点中「复苏」并进入加载界面（思考日志原话：「点击『复苏』后，画面进入了加载界面」）。

### A.4 关键实测（服务端日志 12996 请求统计）

| 配置 | 图像 token | n | 服务端 p50 | prefill p50 |
|---|---:|---:|---:|---:|
| 1280 宽 | 880 | 2689 | 209 ms | 145 ms |
| **896 宽（现用）** | **448** | 10307 | **160 ms** | **96 ms** |
| decode（两代一致） | — | — | ~60 ms | — |

- **参考图 4080 = 141 ms**，我们 896 宽 = 160 ms，差距 19 ms
- 实机端到端：`p50_step_ms` 204 ms（settle=5 时）/ 313 ms（长会话上下文涨到 49K 时）
- **上下文会累积**：SASH 默认保留 120 帧，长会话 `kv_seq` 可达 49426（101 轮）→ prefill 240 ms。**降 `--action-window-frames` 到 32–48 可压回**

### A.5 今日三项优化的判决

| 项 | 判决 | 关键数据 |
|---|---|---|
| **03 fast-accum** | ❌ **否决** | 真实 prefill 形状下 +0.54 ms（更慢），误差放大 6.4–11.5 倍。截图的 3–5 ms 绑定在其 M=4096/16384 形状，我们 prefill M 只有 545–1442 |
| **09 长草稿 T=8** | ✅ **机制成立，小幅净收益** | 修复 metadata 切片 off-by-one 后：真实玩法 300 帧受控 A/B，T=8 总延迟 173.9 vs 180.9 ms（−3.9%），接受长度 3.65 vs 3.22（+0.43）。开关 `WIDE_VERIFY_T=8`，默认 4 |
| **12 混合流式** | ✅ **机制成立，收益受限** | 真机提前量 p50 **27.9 ms**、危险键正确扣留（对照组 1.4 ms）。但模型少产生移动键，实际兑现有限 |

### A.6 重要教训（避免重犯）

1. **必须 A/B/A 交叉**：同帧包两轮 T=4 测出 prefill 252.9 与 100.7（差 2.5 倍）。不跑对照就会把环境噪声当成优化效果
2. **SASH 计时必须热 JIT**：冷缓存虚高一个量级（8.9 ms vs 0.36 ms/趟）
3. **静态截图测不出真实收益**：T=8 在静帧上接受长度 +1.87，真实玩法只有 +0.43
4. **游戏窗口必须前台**，否则 agent 步进恒为 0 且只报 `game window not focused`（`/api/state` 的字段叫 `error` 不是 `last_error`）
5. **两个 live agent 会抢 8766**：启动前先确认端口，`tmp/kill_live.ps1` 可清理

### A.7 未完成 / 待办

- [ ] `--action-window-frames` 32 vs 120 的延迟/质量对比（预期 prefill 240→150 ms）
- [ ] 长会话上下文上限策略（定期 reset 或在服务端压实）
- [ ] 真机连续跑通一个完整任务（当前能自主复活、赶路、绕障，未验证完整目标）
- [ ] 客户端无落盘日志：每步「动作+画面+延迟」读不回来，建议给 `live/main.py` 加 JSONL
- [ ] `WIDE_VERIFY_T=8` 灰度上线（−3.9%，需连续实录再确认）

### A.8 关键文件

| 路径 | 说明 |
|---|---|
| `live/agent.py` | 主循环；`_press/_apply_keys/_wait_settle`、双后端分支 |
| `live/capture.py` | WGC 抓屏；`cursor_capture=True`（关键） |
| `live/sash_client.py` | 官方协议客户端（只发 system+当前帧+observation_index） |
| `vendor/lumine2-ada-pr6/server/` | SASH 服务端（PR #6，SHA 19ff169） |
| `.venv-sash/` | Python 3.13 + torch 2.12+cu130（**必须用这个跑服务端**） |
| `tmp/sash_8000_live2.jsonl` | 服务端逐请求日志（prefill/decode/total/image_tok） |
| `tmp/force_fg.ps1` / `tmp/kill_live.ps1` | 强制前台 / 杀 agent |
| `HANDOVER.md` §14–§18 | 长草稿与真实玩法 A/B 的过程与证据 |

---
## §F prefill CUDA graph：社区调研结论与实施蓝图（2026-12-05 05:35）

> sub `pf-scout` 调研 vLLM / SGLang / TensorRT-LLM / fla 的 prefill 图实现。本节记录**可直接执行的结论**。

### F.1 两条被排除的捷径

| 捷径 | 排除理由 |
|---|---|
| 预计算 `chunk_indices` 消除主机侧同步（fla PR #1132） | **不适用**：我们调 `chunk_gated_delta_rule` 时 `cu_seqlens=None`，走 dense 路径，`chunk_indices` 本来就是 `None`（`fla/ops/gated_delta_rule/chunk.py:280-281`） |
| `torch.compile(mode='reduce-overhead')` | **已实测挂死**（4 分钟无输出）。vLLM PR #51012 在 2026-08 也把 Qwen3.5 从 `@support_torch_compile` 整体切走，改 breakable CUDA graph；`cudagraph_trees` 遇到 fla 的 host sync 是**永久 hang 而非报错**（fla RFC #1155 第 2 条） |
| 装 fla main（`use_graph=True` + `prepare_chunk_indices_static`） | PR #1453 **仍是 draft**，作者自述「No production speedup is claimed」；本机 fla 0.5.0 无此 API |

### F.2 那 83 ms 的真实构成

`ChunkGatedDeltaRuleFunction` 的 CPU self 时间 = `chunk_gated_delta_rule_fwd` 内部十几条 Triton 链（`chunk_local_cumsum` / `chunk_fwd_h` / `chunk_fwd_o` / `recompute_w_u_fwd` / `solve_tril` …）的**启动开销**，24 层累加。

→ **只有图捕获能消掉**（回放跳过全部 Python）。

### F.3 可复用的实现（按可抄程度排序）

| 实现 | 关键文件 | 抄什么 |
|---|---|---|
| **SGLang breakable CUDA graph** | `runner_backend_utils/breakable_cuda_graph/breakable_cuda_graph.py` | `@eager_on_graph` 切段：把 GDN 的 attention op 留 eager，其余进图。PR #17613 实测 +14.3% |
| vLLM `CudaGraphManager` | `vllm/v1/worker/gpu/cudagraph_utils.py` | 按 `BatchDescriptor(num_tokens, num_reqs, uniform)` 分桶 dispatch；prefill 按 **token 数**索引 |
| 本仓 ViT 图 | `engine.py:1400-1423` | 静态缓冲 + `copy_` + `replay()` 的最小骨架 |

**关键判据**：vLLM 文档明确「uniform decode 按 request 数索引，**prefill 等非 uniform 按 token 数索引**」。我们的形状**恒定 461 token**，所以只需要**一张精确图**，不需要 padding 到桶——这正好绕开 SGLang PR #49613 指出的「SM89 上 padding 会导致 M-dependent 数值漂移」问题。

### F.4 实施蓝图（按此顺序，每步可回退）

| # | 改动 | 文件:行 | 风险 |
|---|---|---|---|
| 1 | 新增 device 标量 `ex._pf_pos`，每轮 `fill_(kv_start)` | `engine.py` Req/executor | 低 |
| 2 | `prefill_attn` 从 `ex._pf_pos` 读偏移，不再用 int 形参；`end = _pf_pos + T` 改 device 加法；`_tok_flat` 接受 device 标量 | `kernels/kv_backend.py:256-269` | **中**（Triton 内核签名） |
| 3 | `attn_prefill` / `_prefill_layers` 透传 device 位置 | `engine.py:691,793` | 低 |
| 4 | `_prefill` 按 `(T, use_mrope, skip_lm, mtp_cap)` 捕获裸 `torch.cuda.CUDAGraph`；静态缓冲 `x`/`rope_cos`/`rope_sin` 拷入后 replay | `engine.py:845` | 中 |
| 5 | 数值验证：300 帧逐位比对 logits（eager vs graph） | 新脚本 | 低 |
| 6 | 计时 A/B | 复用 `tmp/final_measure.py` | 低 |

**有利条件**：
- GDN 的 `chunk_gated_delta_rule` **不依赖 `kv_start`**（只操作递归状态 `rec_in`），天然可图化，不用动 fla。
- `rec_in.copy_(state)`、`conv.copy_(...)` 都是**原地写持久缓冲**，图友好。
- 形状恒定 → 图变体矩阵只有 1 个。

**预计收益**：prefill 130 → ~50 ms（CPU 派发 115 ms 消失）。step 176 → ~96 ms，**满负载下 ~10 Hz**。

### F.5 回退开关要求

必须 `LUMINE2_PREFILL_GRAPH=1` 才启用，默认关闭；任一数值验证失败立即置 0，不阻塞现行路径。

### F.6 实施结果（2026-12-05 06:10 · sub `pf-impl`）

**结论：做成了，但收益是 prefill -24%，不是蓝图预计的 -62%。** 开关 `PREFILL_GRAPH` 默认关闭、打开后与 eager **逐位一致**（56 次 prefill 的 logits / last hidden max abs diff = **0**，argmax 56/56 一致），端到端 prefill p50 **75 → 57 ms**、p95 **91 → 69 ms**，STEP p50 **182 → 155 ms（5.49 → 6.45 Hz）**。

达不到 -62% 的原因见「为什么没到 -62%」：蓝图假设的 461-token 恒定形状并不成立，真实工作负载有 19 种形状；图外还留下 ViT、prompt 组装、采样等固定开销。

#### 改了哪些文件

| 文件:行 | 改动 |
|---|---|
| `kernels/paged_kv.py:77` | `_tok_flat` 接受 device 标量 offset（图内算页索引）；int 路径逐字节不变 |
| `kernels/paged_kv.py:367` | 新增 `prefill_nsplit(kv_len)`：split-K 分桶的单一来源，eager 与图共用，避免两边选出不同 grid |
| `kernels/paged_kv.py:444` | 新增 `_prefill_attn_split_kernel_fp8_paged_dev`：与 host 版**逐行同构**，只是 `s0/Lk` 改从 `KVSEQ` 指针读（`s0 = tl.load(KVSEQ)`，`Lk = s0 + Lq`） |
| `kernels/paged_kv.py:562` | 新增 `fused_prefill_attn_fp8_paged_dev`：O/LSE/OUT 工作区按 (T,nsplit,dtype) 缓存，捕获内零分配 |
| `kernels/kv_backend.py:30` | `prefill_graph_enabled()`（走 config）+ `set_prefill_graph_override()`（**仅**诊断 A/B 用） |
| `kernels/kv_backend.py:288` | `PagedFP8Backend.prefill_attn`：开关打开时游标取 `ex._pf_pos`、`end = pos + T`（device）、`kv_seqlens.copy_(end)`；`_pf_cu_q[1] = T` 这个 host 标量写只在非图路径执行 |
| `engine.py:58` | 引入开关与 `sash.kernels.paged_kv as _pkv` |
| `engine.py:853` | 图变体库参数：`MAX_VARIANTS=6`、`CAPTURE_AFTER=2`（同一形状第 2 次出现才捕获，避免给一次性形状付捕获成本） |
| `engine.py:859-947` | `_PrefillGraph` / `_prefill_graph_eligible` / `_prefill_gdn_snapshot,restore` / `_prefill_graph_entry`（ViT 图同款骨架：静态缓冲 + 3 次预热 + 侧流捕获） |
| `engine.py:1008,1046` | 每条 prefill 路径（单块 + 长切块）都 `_pf_pos.fill_(req.pos)` |
| `engine.py:1020` | 回放，并累加 `_pf_graph_replays`（诊断计数） |
| `engine.py:1640` | executor 新增 `_pf_pos`(int64 device) / `_pf_nsplit` / `_pf_graph_replays` |
| `engine.py:3153` | 末尾按需挂载 A/B 诊断（`LUMINE2_PREFILL_GRAPH_AB=1` 时才执行，否则零开销） |
| `config.py:220` | 注册 `PREFILL_GRAPH`（bool，默认 `0`，HARDWARE 组） |
| `config.py:373` | `LUMINE2_<NAME>` 前缀别名：`LUMINE2_PREFILL_GRAPH=1` 等价于 `PREFILL_GRAPH=1` |
| `config.py:386` | `prefill_ab_enabled()`：诊断专用开关，故意不进 SETTINGS |
| `diagnostics/prefill_graph_ab.py`（新） | 进程内 A/B：同一状态跑 eager → 回滚 → graph → 回滚 → eager 对照，逐位比对并写 `tmp/prefill_graph_ab.jsonl` |

文档同步：`docs/CONFIGURATION.md`、`docs/CONFIGURATION.zh-CN.md` 已重新生成（`tests/test_config.py` 校验它们与 registry 一致）。

#### 把蓝图从「能图化」变成「能跑」的三个坑

1. **device 游标必须每条路径都刷新。** 第一版只在回放分支 `fill_`，于是没进图的形状（长 prefill、一次性小形状）走 eager 却让 attention 读了**陈旧游标**，把 K/V 写到错误的 KV 行、写脏上下文。症状很隐蔽：eager↔eager 的对照组自己就先不一致了（最大 25.2）。修好后对照差异归 0。**教训：凡是「图内读 device 状态」，图外每条分支都得把该状态维护对。**
2. **捕获会推进 GDN 递推状态。** `rec_in`/`conv` 是原地持久缓冲，预热 3 次 + 捕获 1 次就是 4 次前进，必须回滚，否则第一次真正回放会从错了 4 步的状态出发。`_prefill_gdn_snapshot/_restore` 在捕获前后克隆并写回 24 层的 `conv`+`rec_in`（约 48 MB），只有真正 replay 的那一次被保留。
3. **`ex._pf_cu_q[1] = T` 是 host→device 标量写，CUDA graph capture 直接拒绝**：`Cannot copy between CPU and CUDA tensors during CUDA graph capture unless the CPU tensor is pinned`。该缓冲只有 SM120 分支读，图模式（SM89）用不到，故只在非图路径执行。

另外：捕获取失败一次就永久锁定（`_pf_graph_disabled`），不让某个形状每帧重试；捕获失败只打印并回落 eager，不影响服务。

#### 数值报告（30 帧 / 56 次 prefill）

方法：**同一进程内**对每次 prefill 先存快照（24 层 `conv`/`rec_in`、`kv_seq`、`req.pos`/`rope_pos`、MTP 缓存与全部 prefill hint），跑 eager 存 logits，回滚到同一状态跑 graph，再回滚跑一遍 eager 作对照。31 次由真实回放产出（`replays=31`）。

| 比较 | max abs diff | argmax 一致率 |
|---|---|---|
| **graph vs eager（logits，248k 维）** | **0** | **56/56** |
| **graph vs eager（last hidden）** | **0** | — |
| eager vs eager（对照组，验证测量本身确定性） | 0 | 56/56 |

→ 不是「1e-3 以内」，是**逐位相同**。原因：图里跑的是同一批 kernel、同一 grid、同一 nsplit，唯一区别是 `s0/Lk` 从 device 标量读；连 `nsplit` 都按 `prefill_nsplit(req.pos + T)` 复刻 eager 的分桶（图 key 含 nsplit，切桶时重捕一张）。

#### 性能报告（300 帧实录，同一启动命令，仅 `PREFILL_GRAPH` 不同）

| 指标 | eager | graph | 变化 |
|---|---|---|---|
| prefill p50 | 75 ms | **57 ms** | **-24.0%** |
| prefill p75 | 80 ms | 63 ms | -21.3% |
| prefill p95 | 91 ms | **69 ms** | **-24.2%** |
| decode p50 / p95 | 44 / 65 ms | 35 / 47 ms | 无关（长度由采样决定，见下） |
| total p50 | 126 ms | **99 ms** | **-21.5%** |
| total p95 | 164 ms | **119 ms** | -27.4% |
| STEP p50（total + 56 ms 客户端） | 182 ms → 5.49 Hz | **155 ms → 6.45 Hz** | **帧率 +17.5%** |

两条轨迹的 thinking 长度不完全相同（tokens/step 13.8 vs 12.3，`REASONING_TEMPERATURE=0.01` 只能压窄不能对齐），因此再给一组**按上下文长度分桶**的 prefill p50，消除轨迹差异：

| kv 区间 | n | eager | graph | 变化 |
|---|---|---|---|---|
| 0–4096 | 14 | 76 | 55 | -27.6% |
| 4096–8192 | 32 | 76 | 57 | -25.0% |
| 8192–12288 | 33 | 76 | 58 | -23.7% |
| 12288–16384 | 30 | 74 | 59 | -20.3% |
| 16384+ | 179 | 75 | 55 | -26.7% |

各上下文长度上收益一致（-20% ~ -28%），不是某一档的偶然。

**同状态背靠背配对**（A/B 工具内，n=27，每次 prefill 前后 `cuda.synchronize`）：**78.6 ms → 50.3 ms（-36%）**。这比端到端 -24% 更干净，因为端到端还含 ViT、prompt 组装、采样等图外固定开销。

300 帧内实际捕获 6 张图（`variants` 占满）：`T=896`(skip_lm_head)、`T=893`、`T=128`、`T=461 @ nsplit=2/4/8`。稳态主形状 `T=461 @ nsplit=8` 在图内。

#### 为什么没到蓝图预计的 -62%（prefill 130 → ~50）

1. **蓝图的前提「形状恒定 461」不成立。** 实测一次会话里出现 19 种 prefill 形状：`T=461`(18)、`T=460`(11)、`T=896/893/897`(12，带图的前缀重建)、`T=2365/2368`(长前缀)、以及 `128/320/319/65/64/32/19/17/2/1` 等收尾形状。只有 461/460 是稳态，其余是启动、前缀重建、格式重试产生的一次性形状，仍然走 eager。
2. **图外开销不变。** `_prefill` 里的 ViT（已有自己的图）、embedding、`insert_vision`、`_populate_mtp_prefill_chunk`（host 记账）、采样/解码都不在本次捕获范围内；本机基线的 prefill 75 ms 里，图内那 32 层约 50 ms，其余 ~25 ms 是这些。
3. **基线本身比 §F 记录的低。** §D/§F 的 130–137 ms 是在有 GPU 争抢、未锁频时测的；现在游戏在核显、`nvidia-smi -lgc 2400,3105` 锁频后，eager prefill 只有 75 ms（CPU 派发被更强的单核/更少抢占压下去了），所以可消除的绝对量比预期小。

#### 已知限制 / 还能继续做

- 变体库 6 格、先到先占：`T=896/893/128` 三张一次性图占了半壁，`T=460` 没排上仍是 eager。改成 LRU 淘汰（或放宽到 10 格，单图私有 mempool 约几十 MB）还能再抠一点。
- 长 prefill（`T > PREFILL_CHUNK=2048`）走切块 eager，不进图：切块形状随上下文变化，不在本次目标里。
- 只在 SM89 + `paged_fp8` + 单卡（`tp_ctx is None`）下生效；SM120（CuTeDSL prefill）与 TP2 自动回落 eager。
- 图池显存未单独计量；300 帧全程无 OOM、`/health` 正常。
- **本机复测注意**：`ops_edit_file` 会保留 mtime，`__pycache__` 里的旧 `.pyc` 可能盖住源码（本次踩过，导致一轮测量跑的是旧代码）。测前跑 `tmp/purge_pyc.py`，或直接用 `tmp/pf_graph_measure.py`（开头自动清 pyc）。

#### 复现

```bash
P=D:/ai/lumine2-live/.venv/Scripts/python.exe   # 客户端解释器（有 cv2）
$P tmp/pf_graph_measure.py 30  1 1   # 数值 A/B：逐位比对 + 配对计时
$P tmp/pf_graph_measure.py 300 0 0   # 计时 A/B：关闭（基线）
$P tmp/pf_graph_measure.py 300 1 0   # 计时 A/B：打开
```

单测：`python -m unittest tests.test_config tests.test_paged_kv` 全绿（20 tests）。


### F.7 重启后真机验证（2026-12-05 07:00 · 显示器接核显 + 发射率解锁 + 内存 3200）

**硬件/系统变化**（用户操作）：重启、解开 ADA 发射率、内存 3200、**显示器从 4090 改接 Intel UHD 770**。

**重启会丢、必须重做的环境项**：
```bat
reg add "HKCU\Software\Microsoft\DirectX\UserGpuPreferences" /v "D:\Genshin Impact\Genshin Impact Game\YuanShen.exe" /t REG_SZ /d "GpuPreference=1;" /f
nvidia-smi -lgc 2400,3105
```

#### F.7.1 决定性改善：显示器接核显后抓帧质量跃升

| 指标 | 显示器接 4090 时 | **显示器接核显后** |
|---|---|---|
| 抓帧 fps | 15.1 | **24.4** |
| 帧龄 p50 / max | 47 ms | **0 / 16 ms** |

原因：不再有 iGPU 与 4090 之间的跨适配器 4K 拷贝，WGC 直接同适配器抓取。帧龄从 47 ms 降到约 8 ms，纯赚。

#### F.7.2 300 帧回放 A/B（游戏跑在核显上）

| 臂 | prefill p50 | decode p50 | total p50 | STEP p50 | 步频 |
|---|---|---|---|---|---|
| eager | 118 | 46 | 171 | 227 ms | 4.40 Hz |
| **graph** | **50** | 36 | **95** | **151 ms** | **6.61 Hz** |
| 变化 | **-57.6%** | -21.7% | **-44.4%** | -33.5% | **+50%** |

注意：**游戏开着（核显）+ 图** 的 prefill 50 ms，比 sub 报告的「游戏全关 + 图」57 ms 还低——因为 4090 现在完全不承担显示职责。

#### F.7.3 真机端到端（live.main，游戏在核显，PREFILL_GRAPH=1）

| 指标 | 数值 |
|---|---|
| `p50_step_ms` | **159.6 – 162.6 ms** |
| `p50_infer_ms` | 116.5 – 119.3 ms |
| `fps_obs` | 15.1 – 16.3 |
| **等效步频** | **约 6.2 Hz** |

图捕获证据（服务端日志，UTF-8）：
```
[prefill graph] captured T=461 m_keep=461 nsplit=2 skip_lm_head=False variants=4
[prefill graph] captured T=461 m_keep=461 nsplit=4 skip_lm_head=False variants=5
[prefill graph] captured T=461 m_keep=461 nsplit=8 skip_lm_head=False variants=6
```
变体库共 6 格：T=896 / 893 / 128 / 461（三种 nsplit）。

#### F.7.4 全程进展汇总

| 阶段 | 单步 | 步频 | 关键动作 |
|---|---|---|---|
| 昨晚基线 | 302–313 ms | 3.2–3.3 Hz | 游戏抢 4090 |
| 游戏移核显 + 锁频 + 优先级 | 约 232 ms | 4.3 Hz | 消除 2.3 倍时间片争抢 |
| **+ prefill CUDA graph** | **160 ms** | **6.2 Hz** | 消除 115 ms Python 派发 |
| 回放极限（无游戏） | 151 ms | 6.6 Hz | — |

**5 Hz 目标已达成并超出 24%。**

#### F.7.5 剩余可压项

| 项 | 可得 | 状态 |
|---|---|---|
| `fps_obs` 只有 15.5（抓帧线程上限），帧龄约 31 ms | -15~20 ms | 未查，值得查 |
| decode 36–46 ms | MTP T=8 可再省约 8 ms | 已验机制，未接线 |
| 图外开销（ViT / insert_vision / MTP 记账 / 采样） | prefill 50 ms 里仍有一部分在图外 | 需再剖析 |

## §E prefill 剖析定论：CPU launch-bound（2026-12-05 05:10 · torch.profiler，5 次 prefill）

> 目的：查清 §D.4 那 ~60–130 ms 的每请求固定开销到底在 GPU 还是 CPU 上。方法：**不改 vendor 代码**，用 `tmp/prof_server.py` 经 `runpy` 启动服务端，在 `sash.engine._prefill` 上套 `torch.profiler`（CPU+CUDA），跑 5 次后打印归因。

### E.1 结论：CPU 时间 ≈ GPU 时间的 7 倍

| 指标 | 第 3 次 (T=65) | 第 4 次 (T=64) |
|---|---|---|
| wall | 294 ms（含 profiler 开销） | 353 ms |
| **GPU self 合计** | **25.5 ms** | **21.8 ms** |
| **CPU self 合计** | **168.9 ms** | **189.2 ms** |
| 不同 op 数 | 114 | 114 |

**prefill 是 CPU 提交瓶颈，GPU 大部分时间在空转。**

### E.2 CPU 侧归因（top）

| 项 | 时间 | 调用数 | 单次 |
|---|---|---|---|
| **`ChunkGatedDeltaRuleFunction`** | **83.6–95.0 ms** | 24 | **3.5–4.0 ms** |
| `cuLaunchKernelEx` | 14.2–16.8 ms | 345 | 44–49 µs |
| `aten::_scaled_mm` | 16.2 ms | 128 | 127 µs |
| `cudaLaunchKernel` | 9.4–10.7 ms | 164 | 57–65 µs |
| `aten::empty` | 8.0–9.7 ms | 632 | 13–15 µs |

**GDN（Gated Delta Rule）一层 3.5 ms 的 Python 派发开销 × 24 层 = 84 ms，占 CPU 总量的一半。** 其余是 345+164 次 kernel 启动（每次 44–65 µs）与 632 次小张量分配。

### E.3 GPU 侧（说明不是算力问题）

| kernel | 时间 | 调用数 |
|---|---|---|
| `aten::_scaled_mm` | 9.2–11.0 ms | 128 |
| `sm89_xmma_gemm_e4m3f32...tilesize64x64x64` | 8.5–10.1 ms | 96 |
| `sm89_xmma_gemm_...tilesize32x64x64` | 0.7–0.8 ms | 32 |
| `ChunkGatedDeltaRule` / GDN 三个 kernel | 1.7 ms | 24+24+24 |
| `_fused_silu_mul_fp8_scaled` / `_fused_add_rms_norm_fp8_scaled` | 0.5 ms | 32+63 |

GPU 总时间 22–26 ms，其中 FP8 GEMM 占 18–21 ms —— **GPU 侧已经没有多少可压的**。

### E.4 这意味着什么

1. **之前对 §D.4 的猜测（kernel 启动开销）方向正确，但量级被低估**：不是 60 ms 里的 40 ms，而是 130 ms 里的 **115 ms** 是 CPU 提交时间。
2. **CUDA graph 是唯一正确解法，且收益远大于预期**：graph 回放会跳过全部 Python 派发（GDN 的 84 ms + 启动的 30 ms 一起消失）。乐观估计 prefill **130 → ~50 ms**。
3. **`torch.compile` 是次优解**：能减少 Python 开销但无法消除（GDN 是 autograd.Function，compile 后仍是每次调用的 Python 边界）。
4. **不要再去动 kernel 层面的优化**：GPU 只有 22 ms，且已被 FP8 GEMM 吃满，任何 kernel 调优上限就是 5–10 ms。

### E.5 实施风险（必须先验证）

- GDN 的 `chunk_gated_delta_rule` 内部可能含 `.item()` / 动态 shape / 数据依赖的控制流，这些**会让 CUDA graph 捕获失败**。第一步应该是写一个单层捕获的最小验证（`torch.cuda.graph` + 一次 replay 对比数值）。
- 上游 `unified_decode_graph`（SM90 默认开）做的是同一类事，但它**只覆盖 decode**；prefill 从未被图化过，属于新工程。
- 必须保留环境变量开关，默认关闭，A/B 通过后再谈上线。

### E.6 复现

```bash
bash D:/ai/lumine2-live/tmp/run_prof.sh
# 输出在 tmp/prof_server.log，grep '=== PREFILL'
```


### E.7 vBIOS 调研结论（sub: vbios-scout）与「硬件路线已死」的判定

**结论：48G 版 4090 不存在 600W vBIOS，硬件路线对本题无效。**

| 问题 | 答案 |
|---|---|
| 48G 有 600W vBIOS 吗 | **没有**。TPU 唯一 48G 条目 `95.02.3C.C0.7B` 字段为 `450 W Limit / Range −67%, +0%`；社区实测一致 |
| 48G 固件来源 | NVIDIA 泄露的 Ada **测试 BIOS**，非品牌 SKU |
| 自己改功耗表再刷 | **死路**：Ada 签名校验，改过的镜像 nvflash 直接拒绝 |
| 刷 24G 的 600W ROM | **禁止**：48G 靠双面 24 颗显存的配置表，刷 24G ROM 会掉容量/黑屏 |
| 450W vs 600W 实际收益 | 出厂频率下**基本无差别**（TPU 专测）；极限超频 +5~8%；**LLM decode 450→350W 只掉 1.4%** |
| 不刷写的替代 | Panchovix `nvidia-vbios-vix-editor` 改 `power_max_w` + loader override（可回滚，需驱动 ≥616.56，我们 616.92 ✅） |
| 降压超频 | 0.95V@2700 / 0.875V@2550 可行，同功耗下持续频率 +3~5% |

**关键判定：这条线对我们无用。** 原因是 §E 的剖析已经证明 prefill 是 **CPU 派发瓶颈（CPU:GPU = 7:1）**，GPU 大部分时间在空转。就算把功耗墙抬到 1000W、把时钟推到 3105 MHz，**收益也接近 0**——GPU 根本不是限制项。scout 自己引用的「450W→350W 只掉 1.4%」正是同一个事实的另一面。

**唯一还有一点价值的旁支**：`gpu-unlock-ada` 在同款 48G 改装卡上把 FP16/BF16 指令吞吐从 164.9 提到 328.9 TF/s（真实 GEMM +12~34%）。但我们的路径是 **FP8 GEMM**，且我们是 CPU-bound，**预计 0 收益**，不值得开。

**因此：不要再在硬件/BIOS/功耗上花时间。** 唯一出路是消除 Python 派发 —— prefill CUDA graph（§E.4）。
## §D 争抢机制定论与 5 Hz 算术（2026-12-05 04:55 · 合成负载 A/B + 1 Hz 遥测）

> 目标（用户）：**实机/负载情况下优化到 5 Hz（≤200 ms/步）**。

### D.1 机制已定论：SM 时间片切分，不是降频

合成负载（4096² BF16 GEMM 循环）把生产现象**精确复现**：

| 臂 | prefill | decode | total p50 | gpu_wall | 倍数 |
|---|---|---|---|---|---|
| SASH 独跑 | 86 | 37 | **131.4** | 126.2 | — |
| SASH + 负载 | 182.5 | 104 | **303.6** | 297.2 | **×2.31** |
| 生产日志（开游戏） | 201 | 78 | **302** | 295 | ×2.3 |

三组独立数据（合成负载、实机日志、早前 A/B）互相印证，倍数一致。

1 Hz 遥测（20 采样）：

| 指标 | 空载 | 满负载 | 判读 |
|---|---|---|---|
| `clocks.sm` | 210（空闲） | **2565–2640 MHz** | **未降频** |
| `power.draw` | 31 W | **449 / 450 W** | 撞功耗墙，但不影响时钟 |
| `utilization.gpu` | 41% | 99% | SM 被占满 |
| `utilization.memory` | 29% | **11%** | 不是带宽瓶颈 |
| `temperature.gpu` | 37 °C | 53 °C | 不是过热 |
| `clocks_throttle_reasons` | 0x1 (idle) | **0x4 (SW_POWER_CAP)** | 功耗封顶，非降频 |

**定论：两个 CUDA 上下文在 SM 上做时间片切分，我们只拿到约 43% 的算力。** 不是功耗墙降频（时钟满速、温度 53 °C），也不是显存带宽（11%）。

推论：**无法从我们这一侧消除**，只能（a）少做 GPU 工作，（b）降低对手方的 GPU 需求。

### D.2 5 Hz 的算术

```
满负载 total ≈ 空载 total × 2.3
要 200 ms  →  空载必须 ≤ 87 ms
当前空载 131 ms  →  需要砍掉 44 ms（−34%）
```

可砍项（全部为实测数字，非估算）：

| 项 | 可得 | 风险 |
|---|---|---|
| **prefill 固定底座 60~86 ms** | 若做成 CUDA graph 捕获，乐观 −40 ms | 需单独窗口；§17 的 `unified_decode_graph` 有行为漂移前科 |
| T=8 推测解码 | −7 ms（decode −20%） | 已验机制，需连续帧复验 |
| `--action-window-frames 120→32` | −10 ms | 牺牲 120→32 帧画面记忆 |
| **游戏侧降 GPU 需求**（限帧率 / 降渲染比例） | 争抢倍数 2.3 → ~1.5 | 用户侧操作 |

**单靠代码到不了 5 Hz**：把上面三项代码改动全做满（−57 ms）也只是空载 74 ms × 2.3 = 170 ms（5.9 Hz）—— 前提是 prefill graph 真的能砍 40 ms，而这一条尚未验证。

**稳妥组合**：prefill 底座 −30 ms + 游戏限帧（2.3→1.5×）= (131−30)×1.5 = **151 ms → 6.6 Hz**。

### D.3 下一步（按性价比）

1. **给 `_executor.prefill` 做 CUDA graph 捕获**（唯一够大的项）。先做 profile 确认 60 ms 确实是 kernel 启动开销：`torch.profiler` 跑 3 轮，看 CPU launch 与 GPU kernel 的时间占比。若 GPU 时间只有 10 ms 而墙钟 70 ms，则确认是启动开销，graph 必有效。
2. **T=8 在负载下复验**（decode 104 ms 是负载下的大项，−20% 即 −21 ms）。
3. **游戏侧限帧**：驱动级 Max Frame Rate 或游戏内渲染比例，目标把争抢从 2.3× 压到 1.5×。

### D.4 环境注意（踩过）

- **游戏失焦即冻结**：失焦后 `clocks.sm` 掉到 210 MHz、`util` 31%、WGC 返回 `NO FRAME`。所以「开游戏测」必须在**同一个长驻后台任务里**完成，任何前台工具调用都会抢走焦点。
- 旧的 `tmp/force_fg.ps1` **把 hwnd 写死成 2498262**，游戏重启后必然失效；已改为 `tmp/focus_game.ps1` 按进程名动态查找（并处理最小化）。
- 抓帧/截图：`tmp/grab_now.py`、`tmp/desk_shot.ps1`。


### D.5 追加：`--action-window-frames` 消融（结论=无效，别再试）

同一批 180 帧连续实录，只改窗口：

| 窗口 | prefill p50 | decode p50 | total p50 |
|---|---|---|---|
| 120（生产） | 88 | 37 | 132.5 |
| 32 | 84 | 36 | 131.4 |
| 8 | 86 | 36 | 132.2 |

**差异全在噪声内（±4 ms）。** 之前由日志回归得到的「0.41 ms / 1K cached token」是**混淆结论**，不要再用：窗口不是杠杆，120 帧的画面记忆是免费的，不要为延迟去牺牲它。

至此，推理侧六个旋钮全部关闭：ViT FP8(0)、图像分辨率(净 0)、SSE(0)、reasoning 簿记(0)、action-window(0)、T=8(−4~12)。**剩下的唯一大项是 `_executor.prefill` 里那 ~60–75 ms 的每请求固定开销。**

### D.6 破墙尝试与实测收益（2026-12-05 04:50）

**功耗墙破不了**：`power.max_limit = 450 W` 是 vBIOS 硬上限，`nvidia-smi -pl 500/600` 被驱动拒绝（"not a valid power limit ... between 150 and 450"）。SM 时钟上限 3105 MHz，负载下只跑 2565–2640 MHz，缺的 18% 就是被功耗封顶吃掉的。

**已实施的两项（并测出收益）**：

| 措施 | 命令 | 效果 |
|---|---|---|
| 原神绑核显（UHD 770），4090 独占 SASH | `reg add "HKCU\Software\Microsoft\DirectX\UserGpuPreferences" /v "<YuanShen.exe>" /t REG_SZ /d "GpuPreference=1;" /f` | 争抢 2.3× → 1.4× |
| 锁 SM 时钟下限 | `nvidia-smi -lgc 2400,3105` | 消除 DVFS 爬升，−18 ms |

| 配置 | prefill | decode | total p50 | 步频 |
|---|---|---|---|---|
| 游戏抢 4090（原始） | 201 | 78 | **302** | 3.3 Hz |
| 游戏在核显，未锁频 | 154 | 41 | **206** | 3.8 Hz |
| 游戏在核显 + 锁频 | 137 | 41 | **188** | 4.1 Hz |
| 游戏最小化 + 锁频 | 130 | 41 | **180** | 4.3 Hz |
| 空载参考（无游戏、无锁、显示在 4090） | 86 | 37 | **131** | — |

关键判读：**最小化只省 8 ms**，说明剩下的 ~50 ms 不是「合成游戏画面」，而是**把游戏挪到核显后 DWM 的跨适配器 4K 拷贝通路**（PCIe），只要显示器还挂在 4090 上就一直在。

**回退**：`/d "GpuPreference=2;"` + `nvidia-smi -rgc`。

**离 5 Hz（200 ms）还差 ~20–40 ms**，剩余杠杆只有 T=8（−8 ms，已验证）和 prefill CUDA graph（−40 ms，待做）。
## §C 推理链路实测账单与三项否决（2026-12-05 04:30 · 连续实录 300 帧，A/B/A）

> 起因：用户要求「继续优化推理链路」。本节所有数字都是**同一批 300 帧连续实录、A/B/A 交叉、生产 system prompt、逐请求顺序发送**测出来的，不是估算。

### C.1 单步推理成本模型（896 宽，448 图 token）

| 组成 | 无游戏（GPU 空闲） | 实机跑游戏 | 备注 |
|---|---|---|---|
| 每请求固定开销 | **~60 ms** | ~140 ms | 纯文本 15 token 也要 60 ms |
| 图像 token | ~12 ms（448 tok） | ~28 ms | 斜率仅 ~0.026 ms/token |
| decode | 32–45 ms | 70–82 ms | 已撞显存带宽墙（4 GB 权重 / 3 ms per step） |
| HTTP 传输 | 3.7–10.7 ms | — | 可忽略 |
| **server total p50** | **129 ms** | **302 ms** | |
| 客户端 client p50 | 128.5 ms | — | 传输仅 +4 ms |

关键结论：**prefill 有 83% 是固定开销，图像 token 只占 12 ms**。所以「降分辨率」和「缩上下文」都不会有肉。

### C.2 三项否决（都有数字）

| 尝试 | 做法 | 结果 | 判决 |
|---|---|---|---|
| **ViT FP8** | `VIT_FP8_OPT=1`（arch_profile 默认仅 SM90 开），Ada 上加载成功、vit_fp8=True | prefill 76 → **77 ms**，total 128.9 → 118.3（decode 噪声） | ❌ 零收益，白改数值。ViT 本来就不是瓶颈 |
| **降图像分辨率** | 896 / 768 / 640 三臂，img_tok 448 / 336 / 220 | prefill 75 / 72 / 68 ms，但 gen 12→18 token 使 decode 44→56，total 124.9 / 134.8 / 124.0 | ❌ 净收益为零，896 是对的 |
| **SSE 流式开销** | 非流式 vs 流式，同 300 帧 | client 132.5 vs **130.7 ms**，prefill 76 vs 79 | ❌ 流式不背锅（反而略快），生产继续用流式 |

顺带否决的还有：
- **`--action-window-frames` 缩窗口**：KV 5K→45K 只让 prefill 97→121 ms（0.41 ms per 1K cached tok）。缩到 32 帧只能省 5~10 ms，不值得牺牲 120 帧画面记忆。
- **reasoning 簿记（`snapshot_reasoning_state` 每回合全量 clone GDN 状态 + 全局同步）**：`--no-reasoning` 下 prefill 仍是 **72 ms**，完全一样 → 不是它。
- **思考轮开销**：只占 2.1% 轮次、6.9% 墙钟时间，动它没意义。

### C.3 真正的大头：游戏渲染抢 GPU（2.3×，整个推理链路）

同一份代码、同一套参数、同样的 token 数，只是「游戏是否在渲染」：

| 时段 | prefill | decode | gpu_wall | total |
|---|---|---|---|---|
| 无游戏（今晚 A/B） | 76 | 45 | — | **129 ms** |
| 实机跑游戏（生产日志 12000-12995） | 201 | 78 | 295 | **302 ms** |

判据：日志里 `gpu_wall_ms / total_ms = 0.98`，且两段 `gpu_wall` 比值 1.96 ≈ `total` 比值 1.97 —— **纯粹是 GPU 内部执行时间翻倍**，不是排队、不是传输、不是客户端。

**结论：实机场景下，145 ms/步 花在跟游戏抢算力上，比所有 kernel 优化加起来都大。** 任何推理侧优化在实机下都会被这个 2.3× 放大（同时也被稀释成比例收益）。

下一步诊断（需要开游戏）：采 `nvidia-smi --query-gpu=clocks.sm,power.draw,power.limit,utilization.gpu,utilization.memory` 1 Hz 时间序列，区分「SM 抢占」与「功耗墙降频」。若 clocks.sm 从 ~2.7 GHz 掉到 ~1.3 GHz，就是 450 W 功耗墙，对策是限游戏帧率 / 降渲染比例（驱动级 Max Frame Rate 或游戏内 FSR）。

### C.4 下一个可攻项：`_executor.prefill` 内部那 60 ms 固定开销

证据链（全部实测）：
- 纯文本 15 token → prefill **60 ms**（GPU 实际算 1 ms 量级）
- 220 图 token → 68 ms；461 token → 72 ms
- `--no-reasoning` 同样 72 ms → 不在 reasoning 簿记
- 在 `_prefill_and_decode` 里 `prefill_ms = e1.elapsed_time(e2)`，e1 在 `_tokenise` 之后、e2 在 `_prefill_reasoning` 之后 → 这 60 ms 就在 `prefill()` 里

最可能成因：**eager prefill 的 kernel 启动开销**（几十层 × 每层十余次小 kernel 启动，M=15 时 GPU 大量空转）。若成立，解法是给 prefill 做 CUDA graph 捕获 —— 但 §17 那次 `unified_decode_graph` 的教训是这类改动有行为漂移风险，必须 A/B 且保留回退开关。**尚未动这条，需要单独窗口。**

### C.5 复现方法（都留在 tmp/）

| 脚本 | 作用 | 结果文件 |
|---|---|---|
| `tmp/ab3.py` | 非流式 / 流式 / ViT-FP8 三臂 | `tmp/ab3_summary.json` |
| `tmp/ab_width.py` | 896/768/640 宽度消融（近贪心采样） | `tmp/abw_summary.json` |
| `tmp/floor_probe.py` | 纯文本 vs 图像 prefill 拆分 | `tmp/floor_probe.jsonl` |
| `tmp/floor_noreason.py` | `--no-reasoning` 对照 | `tmp/floor_noreason.jsonl` |
| `tmp/pf_regress.py` / `tmp/pf_budget.py` / `tmp/contend.py` | 12996 轮日志的回归与分桶 | 直接打印 |

所有脚本自带服务端起停、健康检查与 warmup 剔除（前 12 轮丢弃），跑一次约 4 分钟/臂。

### C.6 落盘时状态

服务端与 agent 均已停止（后台任务被取消）；GPU 空闲 46 GB。以上数字均可复现。

## §B 卡死升级：把小模型救不了的场面交给大模型（2026-12-04 深夜 · 可行性评估，未实施）

> 用户提出：「全链路上，这个小模型还是容易卡死的，增加一条决策，卡死或者困惑的时候对大模型进行请求，这个可行吗？」
> 结论：**可行，而且是全链路里性价比最高的一处外挂——按需付费**。但顺序必须是「先测量，再接线」，理由见 B.1。

### B.1 先把「卡死」分成三类（今晚的真实证据）

| 类型 | 今晚的实例 | 大模型能救吗 | 真正的修法 |
|---|---|---|---|
| ① 执行层失灵 / 失明 | `set_key('LMB')` 静默返回 False，整晚点击从未发出；`cursor_capture=False` 模型看不见指针 | **不能**，大模型的建议会被同一个坏执行层吞掉 | 已修：`live/agent.py` `_press()` 走 `set_mouse_button`；`live/capture.py` `cursor_capture=True` |
| ② 知识缺口 | 卡在地图，不知道该按住左键拖动 | 能，一句话就够 | 改 `config.json` 的 instruction 同样能，零延迟零成本（今晚就是这么解决的） |
| ③ 策略 / 探索困惑 | 雪原反复冻死；不知道去哪、任务目标是什么 | **能，而且只有大模型能** | 升级大模型 |

**判断**：只有 ③（以及 ② 里 instruction 尚未覆盖的新 UI）值得升级。① 必须先清零，否则升级收益被稀释——今晚的日志证据恰恰是「推理正确、执行失效」。

### B.2 检测器（客户端就能算，不需要读游戏内存）

| 信号 | 怎么算 | 阈值建议 | 误报场景 |
|---|---|---|---|
| 动作完全重复 | 最近 N 步的动作块文本相同 | ≥6 步 | 站着等 NPC 对话 |
| 画面静止 | 缩略灰度帧差均值 | 连续 ≥8 步 < 0.8 | 过场动画 |
| 思考困惑词 | thought 命中 不确定 / 看不到 / 卡住 / 为什么 / 需要…但 | 20 步内 2 次 | 模型习惯性自问 |
| 格式失败 | HTTP 500、8 次重试耗尽、ValueError | 连续 3 次 | 无 |
| 空动作 | 动作全 0 且无按键 | 连续 ≥8 步 | 正常「观察」动作 |

判定规则：**两类以上信号同时成立**才升级，压误报。

### B.3 三条注入通道（关键发现：上游已经把注入口备好了）

**通道 A · 改 system prompt —— 服务端原生支持，最可靠**

`server.py:1411`：`if has_context and system != _state.system_prompt:` → `fallback_reset` → 用新的 system + 当前帧冷启重算。
上游注释写明这条路径本来就是给「Adaptive Thinking 把新思考提升成下一条指令」用的，所以 **system prompt 就是设计上的指令注入口**，客户端只需覆盖 `SashClient.system_prompt`。

- 代价：一次冷启 re-prefill，`system_prefix=953` tok + 图像 448 tok ≈ 1.4 K tok（实测冷启 ~150–250 ms）。
- 副作用：建议会一直留在 system 里，必须带过期（建议 40 步）后撤回——撤回又是一次 reset。

**通道 B · user 消息里加 text part —— 不用 reset**

`server.py:566` 的 `_parse_user_content` 已支持 `{"type":"text"}`，`apply_chat_template` 会把它渲染进 prompt；warm 路径只 prefill 当前轮，建议随 action 窗口（120 帧）自然滑出。

- 代价：0 延迟。
- **未验证风险**：训练分布是「图像 only」的 user 轮，塞文本可能让 `<|action_start|>` 概率下降、破坏格式。一次探针请求就能证伪，这是唯一不敢凭代码断言的点。

**通道 C · 大模型直接下动作宏**

让大模型输出结构化动作（如 `{"hold":"LMB","dx":300,"slices":6,"steps":3}`），客户端用同一个 `_apply_slice` 播放，完全不经小模型。
对 ② 类（手势 / UI）最有效。推荐与 A 组合：**A 负责「下一步干什么」，C 负责「手上怎么动」**。

### B.4 代价预算

| 项 | 数值 |
|---|---|
| 远程 VLM 单次（1 帧 + 200 字上下文） | 0.8–2.0 s，旁路线程，不阻塞 5 fps 主循环 |
| 通道 A 额外 reset | ~150–250 ms（每次升级一次） |
| 频率闸门 | cooldown ≥ 20 s，≤ 20 次 / 小时 |
| 最坏整体延迟影响 | +5% ~ +8%；正常 < 1% |

### B.5 建议实施顺序

1. **先测量（零风险，半天）**：加检测器 + 触发点写 JSONL（信号 / 帧 / 动作 / thought），跑 30–60 min，拿到真实卡死率与类型分布。**这一步决定值不值得做。**
2. **探针验证通道 B（1 次请求）**：文本 part 是否可用。可用走 B（零 reset 成本），不可用走 A。
3. **接大模型**：`escalation.enabled=false` 默认关闭，远程 VLM，通道 A + C。

### B.6 落盘时状态

`未开始`。服务端在跑（`/health` = ok，`episode_turns=703`，`kv_seq=19170`，`system_prefix=953`）；agent `paused=true`、`error=game window not focused`。

## 0. 一句话现状

**直播链路（覆盖层、推流、延迟测量、脚本）已经全部跑通并验证；卡住的只有一件事——模型会复读同一个动作 `W`，或在没有引导历史时输出空动作 `0 0 0`。** 这是接管质量的问题，不是管道问题。

接手后请**先修这个 bug**，不要先动延迟优化。

---

## 1. 当前正在运行的东西

| 服务 | PID | 端口 | 状态 |
|---|---|---|---|
| llama-server（Q8_0） | 48164 | 8099 | 运行中，health ok |
| 覆盖层 + agent | 51620 | 8766 | 运行中，但 **agent 已 paused** |

- agent 处于 `paused=true`，不会注入键鼠。恢复用 `curl -X POST http://127.0.0.1:8766/api/resume`
- **原神进程当前没开**（`Get-Process YuanShen` 为 0）。要真机验证必须先启动游戏并进入可操作画面。
- 覆盖层浏览器窗口可能已关闭；要重新显示见 §5。

停止全部：
```bat
:: 按 PID 杀
powershell -NoProfile -Command "Stop-Process -Id 48164,51620 -Force"
```

---

## 2. 已交付并验证通过的部分（可以信任）

| 能力 | 证据 | 位置 |
|---|---|---|
| bf16 原始权重可跑、输出正确 | `你好，我是一个 AI 语言模型…`；`1+1` → `2` | `D:/ai/models/Lumine2-bf16/`（4 分片 safetensors） |
| 自转 GGUF 正确（第三方那份是坏的） | 同权重三框架交叉验证 | §6 |
| llama.cpp 推理 | Q8_0 62–78 tok/s；Q4_K_M ~86 tok/s | `D:/ai/llama-b12948/bin12/` |
| WGC 抓被遮挡窗口 | 红窗口被蓝窗口覆盖后仍抓到红 | `live/capture.py`、`tools/test_wgc.py` |
| 三栏覆盖层 1920×1080 | 无裁切，指标全部来自运行时 | `web/`、`live/server.py` |
| 推流编码链路 | 录出 10 s / 1920×1080 / H.264+AAC / 2.2 MB，抽帧与画面一致 | `scripts/push_bilibili_test.bat` |
| 单步延迟测量 | p50 887 ms（游戏同跑） | `tools/measure.py` |
| 一键脚本 | `start_llama.bat q8`、`run_live.bat --dry-run` 均可起服务 | 根目录 |

延迟已从 1497 ms 优化到 887 ms（-41%），明细见 `README.md` 的「单步延迟的钱花在哪」和 `bench_results.json`。

---

## 3. 未解决的问题：W 复读 / 空动作

### 3.1 现象

- 无引导历史时：模型对真实原神画面输出 `<|action_start|>0 0 0<|action_sep|>…<|action_end|>`（空动作，站着不动），**14 token 稳定复现**。
- 有引导历史（我们塞的 seed）时：输出 `w` + `mouse=(-2,0,0)`，**与 seed 内容逐字相同**，连续多步不变。

### 3.2 已排除的原因（都有实测）

| 假设 | 测法 | 结果 |
|---|---|---|
| 模型看不懂图 | 黑图/白图/游戏图分别问「什么颜色」 | 黑色/白色/蓝色 ✅ **视觉通路正常** |
| 分辨率太低 | 1280 与 896 各测 | 两者都输出空动作 ❌ 无关 |
| 指令不够明确 | 「推进主线」/「和凯瑟琳对话」/「向前走」 | 全部空动作 ❌ 无关 |
| `<history_rounds>` 填错（我用 0，官方默认 15） | 0 vs 15 交叉 | 无差别 ❌ 无关 |
| `enable_thinking=False` 干扰 | 传 / 不传 | 无差别 ❌ 无关 |
| 投机解码干扰 | MTP / ngram 开关 | 与动作内容无关 |

### 3.3 最强怀疑（按优先级）

1. **我们自己塞的 seed 历史是元凶**（已确证会复读）。`live/config.py` 的 `seed_turns=2` + `seed_action=…W…`，`live/agent.py::_seed_history()` 在启动和历史重置时都会写入假动作。模型在模仿这段假历史。
   → **第一步就该把 seed 关掉**（`seed_turns=0`），再重新观察无 seed 时的行为。但这只解决「复读 W」，不解决「空动作」。

2. **图像取景不是模型训练分布**。我们抓的是 **3:2 窗口**（1280×853），`Capture.prepare(fit="pad")` 上下补黑边成 16:9。官方客户端是 **1920×1080 全屏 5Hz**，无黑边。
   → 用一张 **原生 1920×1080 全屏截图** 跑同一个 prompt，对比是否还输出空动作。**这是我下一步最想做的实验。**

3. **system prompt 拼法不同**。我们用：
   `client/prompts/games/genshin_impact_cn.txt` + `\n\n` + `client/prompts/modes/reasoning.txt`
   官方服务端用的是 `server/sash/assets/default_prompt.txt`，结尾是：
   ```
   **运行模式**
   <thinking_mode>          ← 填 "Adaptive Thinking" 或 "Instant"

   **当前目标**
   <instruction>
   ```
   两者内容 90% 相同，但**结尾结构不同**（我们那段是「历史思考」说明，官方是「运行模式+当前目标」）。
   → 用官方 `default_prompt.txt`（把两个占位符替换掉）替换 `load_prompts()` 的产物，再测。

4. **缺少动作语法约束**。官方服务端有 `ACTION_GRAMMAR=1`，在 GPU 上对动作 token 做 grammar mask，并在 Instant 模式下**强制首 token 为 `<|action_start|>`**。llama.cpp 没有这层。理论上空动作仍是合法输出，所以这条更像「模型倾向于不动」的放大器，而非根因。

### 3.4 现成的诊断脚本（直接跑）

```bat
cd /d D:/ai/lumine2-live
:: 1) 复现 W 复读，对比无 seed / 有 seed / 1 轮 seed
.venv\Scripts\python.exe tools\diagnose_w.py

:: 2) 对比分辨率与指令（结论：都无关）
.venv\Scripts\python.exe tools\diagnose_passive.py

:: 3) 对比 history_rounds 与 enable_thinking（结论：都无关）
.venv\Scripts\python.exe tools\diagnose_prompt.py

:: 4) 验证视觉通路（黑/白/游戏图 → 黑/白/蓝）
::    见本文件 §7 的代码片段
```

改完 prompt 或取景后，用同一个 `tools/diagnose_w.py` 复测即可对比。

---

## 4. 关键文件地图

```
D:/ai/lumine2-live/
├─ config.json              生产参数（当前 history_frames=10, obs_fps=20, input_width=896, overlap=true）
├─ start_llama.bat          推理服务，start_llama.bat q8|bf16|q6
├─ run_live.bat             主程序，run_live.bat --dry-run 不注入键鼠
├─ live/
│  ├─ agent.py              主循环（seed、焦点检查、执行/推理重叠都在这里）
│  ├─ capture.py            WGC+mss 双后端，prepare() 做 16:9 补边/缩放/JPEG
│  ├─ context.py            历史窗口（overflow_reset 策略）
│  ├─ model.py              llama-server 的 OpenAI 兼容客户端
│  ├─ server.py             覆盖层 WS/HTTP
│  ├─ config.py             参数定义 + extra_prompt（我加的界面状态提示）
│  └─ win.py                Win32 窗口枚举（无 pywin32 依赖）
├─ web/                     覆盖层页面（零构建）
├─ tools/                   diagnose_*.py / measure.py / bench.py / test_wgc.py
├─ scripts/                 推流、窗口布局、置顶不抢焦点
├─ vendor/lumine2-client/   官方客户端源码（复用动作协议、键鼠注入、prompt）
├─ bench_results.json       「优化路径」表的数据源（实测，含失败项）
├─ README.md                完整文档
└─ HANDOVER.md              本文件
```

虚拟环境：`D:/ai/lumine2-live/.venv`（Python 3.11，torch 2.8.0+cu128，从 `D:/ai/seethrough/venv` 复制而来）

---

## 5. 常用操作

```bat
:: 启动推理（另开窗口，保持运行）
start_llama.bat q8

:: 启动主程序（安全调试）
run_live.bat --dry-run

:: 真机接管
run_live.bat

:: 打开覆盖层并置顶不抢焦点（游戏保持前台）
start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" --app="http://127.0.0.1:8766/" --force-device-scale-factor=1 --window-size=1920,1080 --window-position=0,0
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\overlay_topmost.ps1 -WindowTitle "Lumine2" -Borderless -PosY -22 -Height 1110

:: 测延迟
.venv\Scripts\python.exe tools\measure.py --steps 20
```

**注意**
- 覆盖层窗口必须加 `--force-device-scale-factor=1`，否则 150% DPI 下 1920 会变成 2866 物理像素，ffmpeg 抓的区域就对不上。
- `overlay_topmost.ps1` 已做 DPI 感知，`-PosY -22` 是把 Chrome 自带标题条顶出屏幕。
- 游戏**不能最小化**，最小化后 WGC 收 0 帧。

---

## 6. 模型文件的来龙去脉（别再踩）

**HF 上第三方 GGUF（`mradermacher/Lumine2-GGUF`）是坏的。** 三个运行时（llama.cpp b9144 / b12948 / LM Studio）都吐乱码（`1 1 1 1…`、`The 1 is a the of the…`）。

交叉验证结论：
1. 拆融合张量让旧版能加载 → 仍乱
2. 换最新 llama.cpp 直接加载 → 仍乱
3. **bf16 safetensors + transformers → 完全正常**（模型没问题）
4. **官方 converter 自己转 → 正常，47 tok/s**

所以只用自己转的：
```bat
cd D:/ai/llama-b12948/src/llama.cpp-b12948
set PYTHONPATH=D:/ai/llama-b12948/src/llama.cpp-b12948/gguf-py
D:/ai/lumine2-live/.venv/Scripts/python.exe convert_hf_to_gguf.py ^
  "D:/ai/models/Lumine2-bf16" --outfile "D:/ai/models/Lumine2-self/Lumine2-bf16.gguf" --outtype bf16
```

⚠️ **必须设 `PYTHONPATH` 指向仓库自带的 `gguf-py`**。PyPI 上的 `gguf` 0.19.0 缺 `ATTN_QKV_GATE`/`DFLASH` 枚举，会直接报错。

已有模型（`D:/ai/models/Lumine2-self/`）：
- `Lumine2-bf16.gguf` 18.4 GB
- `Lumine2.Q8_0.gguf` 9.1 GB（当前 8099 加载的是这个）
- `Lumine2.Q4_K_M.gguf` 5.6 GB（更快）
- `mmproj-Lumine2-bf16.gguf` 0.92 GB（视觉塔，必需）

**llama-server 必须带 `-sp --reasoning-format none`**，否则 `<|action_start|>` 等特殊 token 会被吞掉，动作解析必失败。

---

## 7. 待办清单（按优先级）

### P0 — 修 W／空动作（先做）
1. `config.json` 里 `loop.seed_turns` 改 0，跑 `tools/diagnose_w.py` 看无 seed 行为
2. **用原生 1920×1080 全屏截图**（不是 3:2 窗口 + 补边）重跑 §3.4，验证取景假设
3. 把 system prompt 换成官方 `server/sash/assets/default_prompt.txt`（替换 `<thinking_mode>` 和 `<instruction>`），重跑
4. 若仍空动作：考虑在客户端**强制首 token 前缀**——把 `messages[-1]` 加一条 assistant 前缀，或用 llama.cpp 的 `chat_template_kwargs` / grammar 约束动作词表
5. 真机验收标准：连续 20 步里动作种类 ≥3 种、且与实际画面变化相关

视觉自检片段：
```python
import cv2, numpy as np, sys; sys.path.insert(0,'.')
from live.capture import Capture; from live.model import LlamaClient; from live.config import Config
c = Config.load(); cli = LlamaClient(c.model.url, c.model.name, max_tokens=48, timeout_s=60)
for name, img in (('黑图', np.zeros((720,1280,3),np.uint8)), ('白图', np.full((720,1280,3),255,np.uint8))):
    b64,_ = Capture.prepare(img, 1280, 82)
    t,i = cli.complete([{"role":"user","content":[{"type":"text","text":"这张图是什么颜色？只回答颜色。"}, cli.image_part(b64)]}])
    print(name, '->', t)
# 期望：黑图 -> 黑色  白图 -> 白色
```

### P1 — 参考图 16 项优化的可行性核查
用户给了一张参考直播截图（RTX4080 实时推理 Lumine2），左栏列了 16 条优化。需要一份**逐项对照表**：哪些是官方引擎本来就有、哪些要 sm89 移植、哪些要定制、哪些对本机没意义。

官方架构（已核实的部分，见 `server/docs/ARCHITECTURE.md`）：
- 架构档案只区分 **SM90（H100）** 和 **SM120（RTX 5090）**，**没有 SM89 分支**（`sash/kernels/arch_profile.py`：`arch_name = "sm90" if is_90 else ("sm120" if is_120 else "generic")`）
- `use_fast_accum = is_90`（只有 Hopper 开 FP8 fast accum）
- KV 后端：`sm90_contig_fp8_vt` 或 `paged_fp8`，**没有 Ada 专用路径**
- 官方要求：Linux/WSL2 + Python 3.13 + **CUDA 13.0/13.3**，且明确写「只有 RTX 5090 和 H100 被适配和测试，其他 GPU 不保证可用」

参考图那 16 项：01 sm89 移植 / 02 分页 KV 原生 FP8 注意力 / 03 cuBLASLt FP8 fast accum / 04 显存超频 / 05 注意力 Q 入寄存器 8warp / 06 首 token 两行投影 / 07 主干 CUDA Graph / 08 gate+up 融合 / 09 长草稿 / 10 各宽 CUDA Graph / 11 宽趟注意力 / 12 按键草稿提前 / 13 原始字节·HEVC 帧传输 / 14 NVDEC 独立上下文 / 15 解码直缩放 / 16 客户端采集

判断线索：
- 01/02/03/05/06/07/08/09/10/11 属于**自研引擎的 kernel 级改动**，官方只给 SM90/SM120 做了，SM89 需要自己移植（工作量大，且 04 显存超频、10/11 多宽 CUDA Graph 是深度调优手段）
- 12（草稿提前）必须**保证未验证草稿绝不执行**，否则会重复/错帧
- 13/14/15 是**远端部署**（PC 采集 + Linux 服务器）才有意义的链路优化，同机单卡收益很小
- 16 客户端采集：我们已经用 WGC 做到了等价效果
- **不要指望 vLLM/SGLang 直接替代**：它们没有 SASH 的 GEMV/缓存复用语义，动作协议也要自己接

### P2 — 其它
- 残余问题：`W` 修好后，需要重新跑 `tools/bench.py` 刷新 `bench_results.json`
- B站 RTMP 实测仍未做（缺推流码），脚本已就绪：`set BILI_RTMP_URL=...` 后跑 `scripts\push_bilibili.bat`

---

## 8. 数据与合规提醒

- 原神用户协议禁止第三方自动化工具，**有封号风险**；建议小号 + 有人看着
- 程序注入的是**系统级键鼠**，不限于游戏窗口，随时 `Ctrl+F12` 停
- B站对「AI 自动操作游戏」直播无明确许可，开播前自行确认

---

## 18. T=8 真实玩法复测（2026-12-04 20:40，B 站实录 300 帧）

素材：B 站 BV1AH4y1R7yC（原神实机，480p），取 150–320s 段，5fps 抽帧，滑窗选 frames 75–375（60s / 300 帧，静态帧 0%）。

### 18.1 四臂对照（同帧包 300 帧，A/B/A 交叉）

| 臂 | rows | srv p50 | gpu p50 | prefill p50 | decode p50 | 接受/步 | 轮数 |
|---|---:|---:|---:|---:|---:|---:|---:|
| A1 T=4 | 298 | 339.8 | 323.8 | 252.9 | 70.5 | 3.37 | 5.38 |
| A1 T=8 | 298 | 446.6 | 423.5 | 335.2 | 75.1 | 4.54 | 4.97 |
| A2 T=4 | 298 | 180.9 | 174.6 | **100.7** | 74.5 | 3.22 | 6.62 |
| **A2 T=8** | 298 | **173.9** | **168.7** | **101.0** | **66.2** | **3.65** | **4.98** |

### 18.2 为什么信 A2 不信 A1
理论预言：宽趟只跑 decode，**不应影响 prefill**。实测：
- A2 两臂 prefill 100.7 vs 101.0（**几乎相同**）→ 符合理论，受控
- A1 两臂 prefill 252.9 vs 335.2（差 82ms）→ 反常，说明 A1 期间环境异常（两臂都被抬高，且 T=8 额外承担 499MB 快照 + 图 bank 的显存压力）

若不跑 A/B/A，就会拿 A1 得出「T=8 更慢 +107ms」的错误结论。

### 18.3 受控结论（A2）
- **总延迟 T=8 略优**：173.9 vs 180.9（−7.0ms，−3.9%）
- decode −8.3ms；验证轮数 6.62 → 4.98（−1.64）
- 接受长度 3.22 → 3.65（**+0.43**，未达 +1 门槛）
- prefill 无差异（101.0 vs 100.7）→ 宽趟确实不碰 prefill

### 18.4 关键修正：静态帧的 +1.87 是上界
真实玩法下接受长度只 +0.43（静态静帧是 +1.87）。原因：`slot_accept_rates` 在真实帧上只有前 3 槽命中（0.833/0.667/0.667，后 4 槽 0.0），确定性草稿的重复率远低于静帧。**此前预警的「5.33 是上界」得到确认。**

### 18.5 真实玩法基线（T=4，A2）
**server_total p50 180.9ms / gpu_wall 174.6ms**——比静态帧的 148.4ms 高 22%，因为每帧不同导致 KV 前缀失效、prefill 从 56ms 升到 100.7ms。这是**真实游戏场景应有的数字**。

### 18.6 建议
- T=8 在真实玩法上是**小幅净收益（−3.9%）**，可作为可选项上线，但收益远小于静帧读数
- 若要更大收益，应解决「草稿命中率低」而非加宽验证宽度
## 17. T=8 宽趟复验：判决翻转为「机制验证通过」（2026-12-04 20:30，覆盖 §14 的 NO-GO）

### 17.1 为什么翻转
§14 判 NO-GO 时，t8 臂有 **50% HTTP 500**，且成功行 sdc 全为 {3:n}——宽趟根本没生效，那组数据测的是「崩溃后的退化态」。
真因是 `decode_step_wide` 的一行切片 off-by-one：`sampled = metadata[D:D+T]`（D=T-1）导致整段 sampled 左移一格，全接受时 bonus 取到残差为空的最后一根候选行 → 占位符 token 0(`!`) → 守卫 8 连败 → 500。

修法：`n_acc = accepts.numel(); n_smp = sampled.numel(); sampled = metadata[n_acc:n_acc+n_smp]`。

### 17.2 同机同包 A/B（4 张静帧 × reps6 / warmup2 / continuous-session，每臂 22 行，均 0 error、action_valid=100%）

| 指标 p50 (ms) | T=4 | T=8（修复后） | Δ |
|---|---:|---:|---:|
| client_wall | 380.7 | **248.4** | −35% |
| server_total | 369.6 | **242.1** | −34% |
| gpu_wall | 342.3 | **220.1** | −36% |
| **server_decode** | 65.4 | **36.4** | **−44%** |
| server_prefill | 266.6 | 173.4 | （口径差异，见下） |
| 接受 token/步 | 3.462 | **5.331** | **+1.87** |
| 验证趟数/轮 | 3.95 | 3.55 | −0.40 |
| accept_rate | 0.829 | 0.914 | +0.085 |

**prefill 差值不是 T=8 的代价**：两臂结束时 kv_seq 分别为 5402 / 9833（T=4 上下文长 1.8×），prefill 266.6 vs 173.4（1.54×）与上下文比例吻合；且 prefill 代码两臂完全相同。

### 17.3 验收判据
- 成功率 100%：两臂 22/22，errors=[] ✓
- 接受长度 5.331 vs 3.462 = **+1.87**（门槛 +1）✓
- p50 各列均优于 T=4 ✓（绝对 141.7 门槛因两臂均有环境负载，今日无法裁决）
- 500 死循环消失：修复前 6 帧同图帧 2/5 必 500；修复后全绿，HTTP500=0/retry=0/drift=0/ids 中 token 0 出现 0 次 ✓
- parity 10/10 ✓、policy 158/158 ✓、**test_config 12/12 全绿**（含 WIDE_* 登记后修复的 `test_settings_are_only_read_through_config`）✓

### 17.4 不能过度宣称的部分（重要）
1. **accept=5.33 是本场景的上界**：4 张静帧重复回放，确定性候选命中率被高估。真实逐帧变化的游戏画面下 replay 命中率会显著下降，收益会缩水——**未测**
2. 绝对延迟（能否压到 141.7ms）需独占安静窗口才能裁决
3. TP2 下宽趟显式关闭；每臂仅 22 行样本

### 17.5 上线条件
- 开关 `WIDE_VERIFY_T=8`，默认 4 不变，适合灰度
- 上线前建议用**连续实录帧包**（≥300 帧、覆盖移动/转向/交互）复测接受率，才能预测真实收益
## 16. 12 混合流式（鼠标+安全键提前放行）（2026-12-04 20:00）

**动机**：官方服务端把 SSE 整轮缓冲（`stream_buffered: true`），客户端分段执行收益恒为 0。改为服务端边解码边按层放行。

### 三层放行
| 层 | 内容 | 放行时机 |
|---|---|---|
| L1 | 鼠标 `dx dy wheel`（`wheel≠0` 除外） | 第一个 `<|action_sep|>` 到达即发 |
| L2 | `W A S D Space Shift Ctrl` | 键段 token 到达即发 |
| L3 | `F E Q R` / 数字 / `Esc Tab M B J Z X C V` / 功能键 / **所有鼠标按钮** | format guard 通过后整段下发 |

理由：移动键按错只造成短暂位移可自愈；交互键按错不可逆（放技能、消耗物品、点错对话选项）。
常量 `sash/stream_early.py:DEFAULT_SAFE_KEYS`，`LUMINE2_STREAM_SAFE_KEYS` 覆盖，总开关 `LUMINE2_STREAM_EARLY=0` 退回整轮缓冲。客户端另有同名白名单做纵深防御。

### 重试语义（关键）
guard 重试逻辑本体未改（KV 回滚、思考前缀、上限、`decode_retry_exhausted` 全原样），只在重试点加 `on_restart()`：
1. 重试瞬间放行器 seal + torn，此后一个字节都不再提前放；
2. finish 发现 reply 不以已放行前缀开头 → 发整段新回复；
3. 客户端拼出两个 `<|action_start|>` → parse_output 抛错 → 停片 + 空动作块（松开已按安全键，不再移动），未放行键零注入；
4. 该帧损失 = 已发生的鼠标相对位移 + 已按下的安全键 + 本帧不执行动作。

### 离线验收（lead 独立复跑）
- `tools/test_action_segments.py` **52/52**：分级等价、畸形注入三例、HTTP 混合流式端到端
- `tools/test_stream_early_server.py` **26/26**：noop/安全键/不安全键/混合片/LB/RB/MB/畸形鼠标/滚轮/重试/环境变量
- CPU 合成：整块 161.6 ms → 分段 92.8 ms（**提前 68.8 ms**）

### 已知取舍
- 某片出现未放行键时，该片及其后各片的鼠标位移要等校验（最多推迟 50~70 ms），总量与终态不变
- 已放行的思考文本会早于校验外泄（客户端只显示不执行）
- 解码挪到常驻单线程后，`triton_jit_guard` 的线程本地状态每线程一份，健康页 `post_warmup_jit_events` 可能变化，需真机核对


### 16.1 真机验收（8004，2026-12-04 20:45）

机制验证通过：`stream_buffered=0`（改前恒 1）、`early_released_chars p50=105`、deltas 5~7（改前恒 1）、`post_warmup_jit_events=[]`（解码挪常驻单线程未诱发 post-warmup JIT）。

| 帧 | 首片放行 | 整块到手 | 提前量 | deltas |
|---|---:|---:|---:|---:|
| #1 冷 | 1098.9 | 1292.9 | 194.0 | 5 |
| #2~#6 热 | 233.3~366.8 | 269.4~389.4 | **16.4~37.2** | 2~7 |
| 对照（整块） | — | — | **0.9 / 1.9 / 1.4** | 1 |

**热帧提前量 p50 = 27.9 ms**，对照组 p50 = 1.4 ms ≈ 0 → 机制在真机成立。

### 16.2 必须说清的两条（否则会高估收益）
1. **27.9 ms 是「可用窗口」，不是「已兑现收益」**：这批帧上模型几乎全吐 `0 0 0`，首片内容本身是 no-op，提前放行不产生实际动作。唯一非零动作是 `F`（白名单外，L3 正确扣留到校验后）。
2. **L2（安全键提前按）真机零样本**：模型不按键 → 没有「W 提前按下」的真实案例，只有 mock + 单测证据（mock：W 79ms 按下、尾段 173ms 到）。
3. L1（鼠标段提前）与 L3（危险键扣留）**真机已验证**；`early_sealed={'end':13,'None':26,'unsafe-key':2}` 与预期一致。

**结论**：机制与安全语义已验证，收益兑现需要真实游戏画面产生移动/鼠标动作，与 T=8 面临同一个瓶颈——**静态帧素材测不出真实收益**。

### 待办（已完成，见 16.1）
真机 6 帧测量（端口 8004）：首注入 / 整块到手 / 提前量 三列；对照组提前量应≈0。基于既有录制的估算为 **p50 23.1 ms**。
## 15. 03 FP8 fast-accum 终审（2026-12-04 19:35，判决=否决）

**截图里的 3~5ms 在本树、本 prefill 形状上不复现。** 开关已实现但默认关闭（`SM89_FAST_ACCUM=0`）。

内核微基准（真实形状：hidden4096/inter12288，M 取自 A 臂 prompt_tokens p50=545/max=1442，固定 seed、交错测量、40 次中位、3 轮）：

| M | 32 层 GEMM 合计 | fast 增量 |
|---:|---:|---:|
| 545（多数步） | 40.1 ms | **+0.54 ms（更慢）** |
| 1024 | 55.8 ms | −0.73 ms（−1.3%） |
| 1442 | 98.3 ms | −6.00 ms（−6.1%），但由单个 down GEMM 贡献，三轮极差 −25.5%~+7.6%（选核抖动） |

- 单形状中位正负各半：q +1.97% / kv −3.01% / up +4.14% / down −1.28%
- decode M=1/4：bf16 −5.1%/+0.9%，**fp32 +15.1%/+54.6%（更慢）**
- 数值：rel err 由 1.34e-4 升至 8.6e-4~1.54e-3（**6.4~11.5 倍**），绝对值 0.1~0.5%
- 端到端 A/A2/B：噪声底 |A−A2| = 21.3 ms >> 预期收益，**不可辨**

**为什么截图能拿到 3~5ms**：他们的大 M 形状（4096/16384）才有 −12%/−22%，而 prefill 实际 M 只有 545~1442。这是形状差异，不是实现差异。

遗留：`tests.test_config::test_settings_are_only_read_through_config` 红——WIDE_* 实验开关直读 os.environ 未走 config.get_*，已要求长草稿线收尾时登记进 config.SETTINGS。
## 14. T=8 宽趟验证 A/B 终审（2026-12-04 19:00，判决=NO-GO）

同包双臂 A/B（t4=8000 / t8=8001，20 步，热态 JIT 增量=0）：

| 指标 | T=4 | T=8 | 门槛 | 结果 |
|---|---:|---:|---|---|
| gpu_wall p50 | 141.7 ms | 220.7 ms | T8 省 ≥15ms | **反向 +79ms，不过** |
| 接受长度/步 | 3.25 | 3.0 | T8 ≥ +1 token | **更短，不过** |
| 验证趟数/轮 | 3.75 | 4.0 | 越少越好 | **更多，不过** |
| 请求成功率 | 100% | 50% | — | 宽趟畸形鼠标头→guard 8 重试耗尽→HTTP 500 |

- 畸形输出：`Mouse action must contain exactly three integers: dx dy wheel`（tmp/sash_8001.jsonl，decode_retry_exhausted→reset）
- 帧包被基准自检判为 smoke_only（<300 帧、跨场景），终审前需按 REQUIRED_RECORDING 采连续实录——但成功行的延迟/接受数已同向不利，修 bug 也翻不了案
- 结论：**SM89 上当前证据不支持 T=8**。工作树保留全部接线（默认关闭、T=4 parity 10/10 零污染），重启条件=连续实录 + 鼠标头 bug 修复 + 接受长度翻盘证据
- 主线不受影响：SASH T=4 portable 稳态 141-156ms（本表左列即实机口径复测），对比交接基线 887ms 的收益已经落袋
### 14.1 根因（tmp/t8_bug_mousehead.md 有最小复现）

宽趟全接受 K=7 后，**bonus 行的 DFA 状态 51（双 sep 之后）目标分布塌缩为单点 token 0**，被提交后触发
`Mouse action must contain exactly three integers` → format guard 8 连重试耗尽 → HTTP 500 → 会话 reset → 缓存销毁 → 死循环。

已排除的（证据齐）：gstates=[3,5,6,8,9,11,13,51] 与离线 DFA 完全一致；采样核逐位等价已证；稀疏头不是原因（全词表头同样塌缩）；8000 同包 0/20 失败。
判定：**确定性回放把 DFA 推进到目标模型分布外的轨迹**（+ 鼠标三元组歧义），不是数值接线 bug。

### 14.2 判决的准确表述（重要修正）

A/B 的 t8 臂有 10/20 行是 HTTP 500，且**成功行的 sdc 全为 {3:n}——宽趟从未出现在成功行**。
也就是说这组 A/B 实际比的是「T=4」对「T=8 崩溃后退化」，**并未测到 T=8 稳态收益**。

而唯一被完整观测到的一次宽趟是：`STEP ok acc=7 → 8 token/趟`（对比 T=4 的 3.25 token/趟）。
**机制本身是work的，且潜在收益约 2.5 倍；杀掉它的是上面那个 bonus 行塌缩 bug。**

因此准确判决是：
- **「按当前实现」= NO-GO**（50% 失败率不可接受，不可上线）
- **「机制」= 未定论**，已有 8 token/趟 的正向信号；修复方向两条已写入 tmp/t8_bug_mousehead.md
- 重启条件：修掉 bonus 行塌缩 + 用连续实录帧包复测（现有 4 张分钟级截图无法测接受率）

## 13. SASH 接入完成 + 宽趟图原型交付（2026-12-04 傍晚，两条 sub 线）

### 13.1 live 管线双后端（已验收）
- `config.json` 新增 `model.backend: "llama" | "sash"`；sash 模式同时把 `model.url` 指到 `http://127.0.0.1:8000`
- 新 `live/sash_client.py`：官方协议（system=官方 default_prompt.txt + 当前帧 + observation_index，服务端自管上下文），`/reset` 透传，指标不造假（服务端没有的字段返回 None）
- `live/agent.py` 双后端分支；**llama 路径零行为变化**（编译+冒烟断言通过）
- 冒烟复跑（热 JIT 缓存口径）：冷首步 239 ms，**稳态增量步 150–155 ms（GPU wall 138–141 ms）**，prompt_tokens 1790→893 证明增量 prefill 生效
- **结论：本机 4090 的 SASH 稳态已追平参考图 4080 的 141 ms（差约 10 ms）**。此前 260–300 ms 的读数混入了 Triton JIT 形状特化冷缓存成本，教训：SASH 计时必须先热形状缓存

### 13.2 宽趟 CUDA Graph 原型（vendor/lumine2-ada-pr6 工作树，仅 1 个 untracked 新文件，默认路径零改动）
- `sash/kernels/wide_graph_generic.py`：宽趟注意力新核（项11，SM89 上现有 decode 核 T≥17 因共享内存 114688>101376 编不过，必须新核）+ 1..32 各宽图 bank（项10），`WIDE_GRAPH_GENERIC=1` 才生效
- 微基准：合成宽趟 eager 2.10–3.80ms → 图 0.13–0.22ms（11.7–22.7x）；GDN 层 46–61x；外推真实 32 趟 28.2ms → 0.93ms
- 数值：新核 vs fp32 参考 max-abs 0.0011–0.0021；录图回放与 eager 逐位一致；游标推进测试通过

### 13.3 诊断修正（重要，推翻 §12 的归因）
1. **generic 分支的 T=4 草稿验证本来就在图里**（engine.setup_graph 无条件安装）——「260→141 差距主因是宽趟没录图」不成立；实测 150 ms 也印证
2. 剩余 ~10 ms 差距在 trunk 的 FP8 GEMM 通路（项03/07/08：fused_fp8_decode=false 时走 fp8w_bf16a_gemm）；项09 长草稿（>3 跳）没启用，宽趟图是为它预备的
3. **静默错误雷区**：gdn_t4/causal_conv1d_t4/spec_sample_t4 把 T=4 写死，喂 T=8/16 只算前 4 token（静默错），喂 T=2 越界读到 6.8e+35 垃圾值。任何宽趟改动必须先做 T 参数化（GDN 是最大一块，真实快照显存约 1.55GB 或走图内条件回滚）
4. 之前强开 UNIFIED_DECODE_GRAPH 后「凯瑟琳 F 消失」的疑似行为漂移，最可能是图内 d0 MTP 先跑改变了 Gumbel 噪声消耗次序，不是回滚错误

### 13.4 待办
- 真机验收：开原神，`run_live.bat --dry-run` 切 sash 后端看动作质量，再真接管（Ctrl+F12 随时停）
- 可选深水区：项09 长草稿（3→N 跳）+ GDN 宽度参数化 + 采样器 N-slot + 图 pool 共享（wide_graph_generic.py 已留接口），做完才有理由再谈 141→<100
- 一键包（zaodonganqi/Lumine2-desktop）天然兼容：官方客户端协议未变，`MODEL_BASE_URL=http://localhost:8000` 即可让桌面端吃 SASH
## 12. 官方 SASH 已在 Windows 原生跑通（2026-12-04 下午，覆盖 §11 的悲观结论）

**§11 说「不能用」只对 main 分支成立。PR #6（SHA 19ff169）的 native Windows portable 路径在本机 4090 实测可用**，与社区一键包（zaodonganqi/Lumine2-desktop，作者即本会话用户）同路线。

### 12.1 本机实测（同 4 张截图、同回放脚本）

| 引擎 | 稳态步 p50 | 会话首步 | 备注 |
|---|---:|---:|---|
| llama.cpp Q4 Instant | 529 ms | — | 12/12 空动作 |
| llama.cpp Q4 强制思考 | 951 ms | — | 9/12 有动作 |
| **SASH 默认（SM89 portable）** | **~260–300 ms** | 450–850 ms | 官方 prompt+明确指令下凯瑟琳帧输出思考+按 F，正确 |
| SASH + FUSED_FP8_DECODE=1, UNIFIED_DECODE_GRAPH=1 | ~280 ms | 1060 ms | **无收益**，且行为漂移（F 消失），已回退 |
| 参考图（4080，深度 sm89 移植） | 141 ms | — | 差距在 07/09 项的 SM90 级内核 |

### 12.2 结论
- FP8 权重由服务端从 bf16 启动时现场量化（180s 就绪 / 热重启 56–64s），无需单独 FP8 权重文件
- SM89 冒烟：`paged_fp8_triton_prefill_smoke: passed`（原生 m16n8k32 FP8 MMA）
- 强开 SM90 开关（fast-accum 除外）不产生收益：真正的 141ms 需要移植 draft-verify 长草稿内核（参考图 09 项，66–78→17ms），是工作量而非配置
- 环境：`.venv-sash`（Python 3.13 + torch 2.12+cu130，SJTU 镜像 1.8GiB/2min16s）；缓存在 D:/ai/.cache；服务在 8000 端口，Adaptive Thinking

### 12.3 GitHub 同类项目调研（降延迟向）

| 项目 | 相关性 | 判断 |
|---|---|---|
| LumineResearch/Lumine2 PR #6/#3/#5 | 直接上游 | 已用；剩余差距需自移植 09 项 |
| NVIDIA cuDNN FlashInfer GDN backend | Qwen3.5 的 Gated DeltaNet 融合解码/验证 | 官方文档存在；GDN 层非瓶颈（13-token 动作解码才是），收益有限 |
| vLLM / SGLang（Qwen3-Next 混合架构支持 + CUDA graph + 投机解码） | 通用引擎 | M=1 单流延迟与 SASH portable 同量级；动作协议、SASH 上下文全要自己接；HANDOVER §7 的判断依然成立 |
| TensorRT-LLM | CUDA graph + FP8 | Qwen3.5 GDN 混合架构支持不明，转换成本高 |
| ONNX Runtime PR #33601（GDN kernel ldmatrix 优化） | 佐证 GDN 优化活跃 | 非本负载瓶颈 |

## 11. 上游 SASH 在 SM89（RTX 4090）上的兼容性核实（2026-12-04 下午）

**结论：上游 SASH 在 SM89 上不可直接用，需要公开 PR #6；且即使打了补丁，SM89 仍走 `generic` 分支，拿不到参考图的 141 ms。**

### 11.1 硬性阻断（已复现）

官方 `sash/kernels/decode_dequant.py::_dq_e4m3_bf16` 用 BF16 打包乘法做 FP8 解包，ptxas 直接拒绝：

```
ptxas error: Feature 'mul.bf16x2' requires .target sm_90 or higher
```

这是 SM90 专属指令，Ada（SM89）没有。**不是配置问题，是二进制的硬限制。**

### 11.2 替代方案数值已验证

改用 `fp8 → fp16 → bf16` 转换路径，逐编码核对：**254 个有限 E4M3 码全部 bit-exact**（NaN 码按上游约定排除）。
复现：`docker exec <cuda13容器> python -B /ai/lumine2-live/docker/smoke_ada_dequant.py --ada-cast`

### 11.3 架构档案（arch_profile.py 实测解析）

```
arch_name='generic'  capability=(8, 9)  sm_count=128
use_fast_accum=False      # 仅 SM90
kv_backend_kind='paged_fp8'
unified_decode_graph=False  # 仅 SM90 默认开
fused_fp8_decode=False      # 仅 SM90 默认开
vit_fp8_opt=False           # 仅 SM90 默认开
```

即 SM89 上：fast-accum、统一解码图、融合 FP8 解码、ViT FP8 **全部关闭**。这就是为什么参考图那 16 项里的 02/03/07/10/11 在 4090 上默认拿不到。

### 11.4 公开的 Ada 移植

- 仓库：`LumineResearch/Lumine2` PR #6（open，未合并）
- 固定 SHA：`19ff169fa797eb95af162052c57d77661736015f`
- 提供：SM89 原生 GQA-packed 分页 FP8 Triton 预填充（`fused_prefill_attn_fp8_paged`，零 BF16 gather）、`ATTENTION_BACKEND=portable` 回退、cuBLASLt row-scale 回退
- **未改 `arch_profile`**，所以 fast-accum 等仍不会自动打开
- 另有两个相关开放 PR：#3（Windows 原生）、`sho0501/Lumine2-sm80-4bit`（SM80/86/89 W4A16 fork）

### 11.5 未复现项（诚实清单）

| 项 | 状态 | 原因 |
|---|---|---|
| 完整 SASH 服务端在 SM89 上跑通 | **未完成** | 容器内 torch 2.12+cu130 依赖反复 TLS 失败；解包归档后 `libtorch_cuda.so` 报 `undefined symbol: ncclCommResume`（NCCL 版本不匹配）。已放弃该路径并清理容器 |
| 参考图 141 ms 服务端单步 | **未复现** | 需要上述服务端 + SM89 内核移植 |
| 参考图 179 ms 端到端 | **未复现** | 同上 |
| 02/03/05/07/08/10/11/12 内核级优化 | **未复现** | 均为官方 SM90/SM120 专属实现，SM89 无现成移植 |
| 04 显存超频 | 未做 | 纯硬件操作 |
| 13/14/15 HEVC·NVDEC | 不适用 | 本机同卡部署，无跨机视频链路 |

### 11.6 测量口径（重要）

**KV 前缀缓存会主导测量结果，不同口径差 2 倍以上：**

| 场景 | 输入宽度 | 模式 | p50 | 空动作 |
|---|---|---|---:|---:|
| 同一张图重复 | 896 | Instant | 608 ms | 12/12 |
| 4 张不同图 | 896 | Instant | **529 ms** | 12/12 |
| 4 张不同图 | 1280 | Instant | 683 ms | 12/12 |
| 4 张不同图 | 896 | 强制思考 | **1295 ms** | 3/12 |
| 4 张不同图 | 1280 | 强制思考 | 1026 ms | 3/12 |

要点：
- **真实游戏每帧都不同，KV 前缀必然失效，应以 1026–1295 ms 为准，不是 608 ms**
- 强制思考**不保证**动作非空：实测仍有 3/12 ≈ 25% 空动作
- 宽度 896→1280 使 Instant 增加约 154 ms（图像 token 约 1.43 倍）

回放脚本：`tools/replay_reference_frames.py`（只走 OpenAI 兼容接口，不注入键鼠）

## 10. 「不走 llama.cpp」实测记录（2026-12-04 上午补）

结论：**两条路都验证过，llama.cpp Q4_K_M（9.5 ms/tok）仍是本机最快引擎，短中期不要换。**

| 路径 | decode | 备注 |
|---|---|---|
| llama.cpp Q4_K_M（现状） | **9.5 ms/tok** | 融合反量化，GEMV 贴带宽上限 |
| Windows 纯 PyTorch eager bf16 | 74–98 ms/tok | torch 曾被装成混版（602 个残留文件）已修好；但无 MSVC→compile 不可用、causal-conv1d 无轮子 |
| Linux 容器 eager（triton 3.4 + fla） | 55.9 ms/tok | 容器基座 python:3.11-slim + pip torch/torchvision/triton/gcc/g++；权重要拷进容器 overlay（挂载盘只有 28 MB/s） |
| Linux 容器 torch.compile reduce-overhead | **30.4 ms/tok** | CUDA Graph 生效，但首次编译 ~10 分钟、prompt 形状一变就重编译（实测 prefill 227s），直播循环不可用 |

关键机理（都实测）：
- decode 是显存带宽瓶颈：GPU 只忙 ~23 ms/step，其余 ~56 ms 是 Python/launch 开销——这就是 PyTorch 打不过 llama.cpp 的原因
- FP8 权重（~9.2 GB）比 Q4（5.8 GB）大 60%，带宽瓶颈下**负收益**；torch._scaled_mm 在 sm89 可用但只在小矩阵 L2 命中时快
- eager 权重量化（int8/int4 现场反量化）必然亏损（流量 2.2–5.7 倍）；只有融合 GEMV 才有效——llama.cpp 本来就是这么做的
- 参考图 16 项里只有 16（客户端采集）我们已等价实现，其余全是官方自研引擎 kernel 级改动，sm89 无现成移植

复现：`docker exec lumine-bench python /ai/lumine2-live/docker/bench_linux.py --model /root/lumine2 [--compile]`；Windows 侧 `tools/bench_torch.py`、`tools/bench_quant.py`。

## 9. 一句话给接手的你

管道是通的，延迟也压到位了；**现在唯一要证明的是「模型真的在看着画面做决策」**。请先做 §7-P0 的第 2、3 条实验（原生 1080p 取景 + 官方 prompt 模板），这两个是成本最低、最可能一击命中的假设。
