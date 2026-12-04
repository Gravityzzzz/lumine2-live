# Lumine2 Live — 覆盖层与服务接口约定 (v1)

本文件是前后端唯一契约。后端实现者与前端实现者都必须严格遵守字段名。

## 运行时端口

| 服务 | 地址 |
| --- | --- |
| 覆盖层 HTTP + WebSocket | `http://127.0.0.1:8765` |
| 推理服务 llama-server | `http://127.0.0.1:8099` (OpenAI 兼容) |

## WebSocket: `ws://127.0.0.1:8765/ws`

服务端单向推送 JSON 文本帧。前端**不得**发送指令（除可选 `{"type":"ping"}`）。

### 1) `hello` — 连接建立时立即发送一次

```json
{
  "type": "hello",
  "title": "Lumine2 实时推理 · 原神实机演示",
  "game": "原神",
  "resolution": [1920, 1080],
  "model": "Lumine2 f16",
  "fps": 6
}
```

### 2) `frame` — 游戏画面帧，默认 6 fps

```json
{ "type": "frame", "jpeg": "<base64, 不含 data: 前缀>", "seq": 1234 }
```

前端把它画进右侧游戏区的 `<img>` 或 canvas。

### 3) `step` — 每完成一步推理发送一次

```json
{
  "type": "step",
  "step": 137,
  "t_unix": 1764800000.123,
  "mode": "instant",              // "instant" | "thinking"
  "thought": "",                  // 本步思考文本，无则 ""
  "action": "W W W W W W",        // 本步按键摘要（空格分隔，可为 ""）
  "mouse": [24, -6, 0],           // dx dy wheel
  "capture_ms": 4.2,              // 抓屏耗时
  "encode_ms": 6.1,               // 缩放+JPEG 耗时
  "queue_ms": 0.8,                // 等待上一个请求空出槽位
  "infer_ms": 742.0,              // 请求发出 → 收到完整响应
  "prefill_ms": 410.0,            // 服务端 prompt 处理（若可得，否则 null）
  "decode_ms": 300.0,             // 服务端生成（若可得，否则 null）
  "tokens": 38,                   // 本步输出 token 数
  "tok_s": 51.2,                  // decode tok/s
  "total_ms": 760.0,              // 一步端到端
  "p50_step_ms": 748.0,
  "p50_infer_ms": 731.0,
  "p95_step_ms": 902.0,
  "steps": 137,
  "uptime_s": 412.0,
  "fps_obs": 4.9,                 // 实际观测帧率
  "vram_gb": 19.4,                // 若可得，否则 null
  "error": null                   // 出错时为字符串
}
```

### 4) `ledger` — 优化路径表，连接时发一次，之后有更新再发

```json
{
  "type": "ledger",
  "updated": "2026-12-03T19:40:00+08:00",
  "rows": [
    {
      "id": "01",
      "name": "抓屏后端 BitBlt → DXGI",
      "before": "6.8 ms",
      "after": "2.1 ms",
      "delta": "-4.7 ms",
      "status": "done"            // "done" | "todo" | "n/a"
    }
  ]
}
```

`id` 为两位字符串（"01".."16"）。`status="todo"` 时前端把 `after`/`delta` 显示为 `—`。

### 5) `stats` — 低频（2 s）汇总

```json
{ "type": "stats", "steps": 137, "tok_s": 51.2, "p50_step_ms": 748.0,
  "p50_infer_ms": 731.0, "fps_obs": 4.9, "vram_gb": 19.4, "uptime_s": 412.0 }
```

## HTTP

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/` | 覆盖层页面 `web/index.html` |
| GET | `/api/state` | 最近的状态快照（与 `step` 同构，外加 `running`) |
| GET | `/api/ledger` | 与 `ledger` 帧同构 |
| GET | `/mock` | 演示模式：用假数据跑满 60 s，用于前端离线验收 |

## 前端实现要求

- 单页、零构建、纯原生 JS/CSS，不允许 CDN 外链（离线可跑）。
- 画布固定 1920×1080，`transform: scale()` 自适应窗口。
- 四个区块（严格对应参考图）：
  1. 顶部通栏标题条：左标题、右侧两个延迟指标 `服务端单步 p50 X → Y ms`、`帧采集 → 回复 p50 179 ms`
  2. 左上「优化路径」表：序号 + 名称 + 数值，等宽数字右对齐
  3. 左下推理日志：等宽滚动，每行 `HH:MM:SS.step N` + 思考文本或动作摘要
  4. 右侧游戏画面：16:9，`object-fit: contain`，右上角叠加小延迟角标
- 深色主题，主色 `#7ad9ff`（青）/`#ffd479`（暖黄强调），背景 `#0b0e13`，字体 `-apple-system, "Microsoft YaHei", sans-serif`，数字用 `Consolas, "Cascadia Mono", monospace`。
- 断线自动重连（1 s 退避），并显示 `RECONNECTING` 角标。
- 收到未知 `type` 必须忽略，不得报错。
