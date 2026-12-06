# Lumine2 Live — 实时视觉推理客户端

> 把视觉语言模型接进原神，做成一个 **6+ Hz 的实时闭环**：抓屏 → 推理 → 注入键鼠。
> 本仓库是**客户端 + 引擎调优补丁**，引擎本体来自上游 [LumineResearch/Lumine2](https://github.com/LumineResearch/Lumine2)。

---

## 成果

同一台机器（RTX 4090 48G / i7-12700K），同一批 300 帧连续实录：

| 阶段 | 单步延迟 | 步频 | 关键动作 |
|---|---|---|---|
| 起点 | 302–313 ms | 3.2–3.3 Hz | 游戏与推理抢同一张 4090 |
| 阶段一 | ~232 ms | 4.3 Hz | 游戏移核显 + 锁 SM 时钟 + CPU 调度调优 |
| 阶段二 | **160 ms** | **6.2 Hz** | **prefill CUDA graph** |
| 回放极限 | 151 ms | 6.6 Hz | — |

服务端单请求：**prefill 50 ms + decode 27–36 ms**（此前 118 / 46）。

---

## 三个核心发现

### 1. 瓶颈不是算力，是 CPU 派发

`torch.profiler` 显示单次 prefill：**CPU 169 ms vs GPU 22 ms（7:1）**，GPU 大部分时间在空转。

最大单项是 GDN 的 `ChunkGatedDeltaRuleFunction` —— 24 层 × 3.5 ms 的 Python 派发开销。

**据此否决了四个看似合理的优化**：

| 尝试 | 实测结果 |
|---|---|
| ViT FP8 | prefill 76 → 77 ms（零收益） |
| 图像分辨率 896→640 | token 砍半只省 7 ms，输出反而变长，净收益为零 |
| SSE 流式 | 132.5 vs 130.7 ms（不是它） |
| action-window 120→8 | 88 / 84 / 86 ms，全在噪声内 |

### 2. 游戏抢 GPU 是 2.3 倍，但不是降频

合成负载精确复现 131 → 304 ms。遥测显示：时钟 **2565–2640 MHz 满速**、显存带宽只用 **11%**、温度 **53 °C**。

→ 是**两个 CUDA 上下文在 SM 上做时间片切分**，不是功耗墙、不是过热、不是带宽。

**解法**：游戏和显示器都接核显，4090 纯计算。附带收益 —— 抓帧从 15.1 fps / 帧龄 47 ms 提升到 **24.4 fps / 帧龄 0–16 ms**（消除跨适配器 4K 拷贝）。

### 3. prefill CUDA graph：数值逐位一致

把 `_prefill_layers` + `gemma_norm` + lm_head 做成一张 CUDA graph，按 `(T, mrope, skip_lm, mtp_cap)` 缓存变体。

| 比较 | max abs diff | argmax |
|---|---|---|
| graph vs eager（248k 维 logits） | **0** | **56/56** |
| eager vs eager（对照组） | 0 | 56/56 |

不是「误差可接受」，是**逐位相同** —— 图内用的是同一批 kernel、同一 grid、同一 nsplit，唯一区别是 KV 偏移从 device 标量读而不是常量。

### prefill 到底还剩多少

49 ms 的成分分解（实测，非估算）：

| 成分 | ms | 占比 |
|---|---|---|
| 图内回放（32 层 + norm + lm_head） | 32.8 | 67% |
| ViT 图回放（448 视觉 token） | 11.4 | 23% |
| MTP 记账 | 2.3 | 4.6% |
| rope 构建 | 1.5 | 3.0% |
| 其余胶水 | ~1.0 | 2% |

**图内是 FP8 GEMM 主导，ViT 已全 fp8，剩下的可榨总量约 2–4 ms。prefill 这条路基本到底了。**

---

## 快速开始

### 1. 获取引擎

```bash
git clone https://github.com/LumineResearch/Lumine2.git lumine2
cd lumine2 && git checkout 19ff169fa797eb95af162052c57d77661736015f
git apply /path/to/lumine2-live/patches/sash-tuning.patch
```

补丁基于上游 `19ff169`（PR #6 portable 路径），共 18 个文件、+5115/−1707 行。

### 2. 环境

```bash
# 服务端：Python 3.13 + torch 2.12.0+cu130 + triton-windows
python -m venv .venv-sash
.venv-sash/Scripts/pip install -r server/requirements.txt

# 客户端：Python 3.11 + opencv
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt
```

### 3. 启动

```bat
:: 服务端
cd lumine2/server
set MODEL_PATH=D:/ai/models/Lumine2-bf16
set TRITON_CACHE_DIR=D:/ai/.cache/triton
set PREFILL_GRAPH=1
set MAX_LEN=32768
.venv-sash\Scripts\python.exe -m sash.server --port 8000 --reasoning ^
  --reasoning-history-rounds 15 --force-thinking-steps 120 ^
  --idle-reset-secs 3600 ^
  --reasoning-temperature 1.0 --reasoning-top-p 0.95 ^
  --action-temperature 1.0 --action-top-p 0.99

:: 客户端
cd lumine2-live
.venv\Scripts\python.exe -m live.main
```

> 采样参数取上游默认值（`sash/config.py:101`）：动作温度 `1.0` / top-p `0.99`，思考温度 `1.0` / top-p `0.95`。
> **不要为了计时可复现把动作温度压到 0.01**：实测 0.01/0.10 会让模型坍缩成恒定空动作（空动作 ≈99%、160 s 内任务距离 0 推进），1.0 才恢复正常决策。

覆盖层页面：http://127.0.0.1:8766

---

## 开关

| 环境变量 | 默认 | 作用 |
|---|---|---|
| `PREFILL_GRAPH` | 0 | prefill CUDA graph，实测 −57% prefill |
| `WIDE_VERIFY_T` | 4 | 设为 8 开启 MTP T=8，decode −25%（p95 略差，建议灰度） |
| `LUMINE2_MINIMAP_ZOOM` | 1 | 把左上角小地图从原始帧裁出、放大 156 px 贴到观测画面左下角（模型唯一能读出「任务在哪个方向」的地方） |
| `LUMINE2_ACTION_STREAM` | 1 | 混合流式：鼠标段先放行，不安全按键等校验 |
| `LUMINE2_STREAM_SAFE_KEYS` | `W A S D Space Shift Ctrl` | 流式安全键白名单 |

全部为环境变量或 `sash/config.py` 设置项，**默认值即生产路径**。

---

## 系统要求

- **GPU**：Ada（SM 8.9）及以上。FP8 路径在 SM89 上需要 `fp8 → fp16 → bf16` 转换（上游的 `mul.bf16x2` 是 SM90 指令）
- **系统**：Windows 10/11（WGC 抓屏）
- **Python**：服务端 3.13，客户端 3.11
- **模型**：`Lumine2-bf16`（不含在本仓库）

### 推荐配置

```bat
:: 把游戏和显示器都接到核显，让独显纯计算
reg add "HKCU\Software\Microsoft\DirectX\UserGpuPreferences" /v "<game.exe>" /t REG_SZ /d "GpuPreference=1;" /f

:: 锁 SM 时钟下限，消除 DVFS 爬升（实测 −18 ms）
nvidia-smi -lgc 2400,3105
```

---

## 目录

```
live/           客户端主循环（抓屏、决策、键鼠注入、覆盖层服务）
tools/          基准测试与回放工具
web/            覆盖层前端
docs/           文档与图像资源
patches/        引擎改动补丁
HANDOVER.md     完整工程记录（含全部实验数据与否决结论）
```

---

## 致谢与声明

- 引擎来自 [LumineResearch/Lumine2](https://github.com/LumineResearch/Lumine2)，遵循其原始许可证
- 本仓库仅包含客户端与调优补丁，**不包含模型权重**
- 仅供技术研究与学习，请遵守游戏服务条款
