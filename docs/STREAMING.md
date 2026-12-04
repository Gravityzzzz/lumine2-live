# Lumine2 Live · B 站直播推流手册

> 面向 Windows 10/11 单屏机器（RTX 4090），**不使用 OBS**：
> 浏览器全屏显示覆盖层页面 → ffmpeg 抓屏 → B 站 RTMP。
> OBS 只作为备选方案写在[第 7 节](#7-obs-备选方案可选)。

---

## ⚠️ 合规提醒（开播前必须读）

1. **B 站对「AI 自动操作游戏」的直播内容没有明确许可。** 平台政策会变，开播前请自行到
   B 站直播规则/社区规范确认当前口径，不要默认"没人管"。
2. **《原神》用户协议禁止使用第三方自动化工具**（脚本、外挂、宏、键鼠模拟、图像识别代打等）。
   本项目的"大模型实时玩原神"属于自动化操作，**存在封号风险**，风险由使用者自行承担。
   项目里不要出现"官方合作""安全不封"之类误导性表述。
3. **推流内容不要包含个人信息**：桌面通知、微信/QQ 弹窗、浏览器书签、文件路径、
   输入法候选词、身份证/手机号/住址、内网 IP、其他账号昵称等，都可能被 1920×1080 全屏抓进去。
   开播前把通知关掉、把桌面清干净，并**用一段 `record_test.flv` 本地自检回放确认画面**。
4. **推流地址里的 `key` 等同于直播间控制权**，不要截图、不要贴群、不要提交到 git。
   本手册和脚本都不会回显它。

---

## 1. 链路总览

```
┌──────────────────────────── Windows 单屏 ────────────────────────────┐
│                                                                      │
│  YuanShen.exe (窗口化 1280x720)          Edge --app (1920x1080 无边框)│
│  ┌──────────────────┐                   ┌──────────────────────────┐ │
│  │  游戏渲染        │  程序截图         │ 覆盖层页面 (FastAPI 提供)│ │
│  │  @ (2600,0)      │ ────────────────► │ 把游戏画面嵌进画面里     │ │
│  └──────────────────┘                   │ <title>Lumine2 Live</title>│ │
│       屏幕外,不会被拍到                 └──────────────────────────┘ │
│                                                    │ 屏幕区域 0,0     │
│                                                    │ 1920x1080        │
└────────────────────────────────────────────────────┼─────────────────┘
                                                     ▼
                                    ffmpeg -f gdigrab → libx264 + AAC
                                                      │
                                                      ▼
                                          B 站 RTMP 推流接收
                                                      │
                                                      ▼
                                                  观众端
```

**为什么不需要 OBS**：覆盖层页面已经把游戏画面合成好了，浏览器全屏显示的就是
"节目画面"本身。OBS 在这里只会多一层合成和缓冲，徒增延迟和故障点。
ffmpeg 的职责就是把这 1920×1080 区域原样编码推出去。

---

## 2. 本次实测到的环境

| 项目 | 实测结果 |
|---|---|
| ffmpeg | **已装**，`ffmpeg 8.1.1-full_build` (gyan.dev)，在 CMD 的 PATH 里 |
| 路径 | `C:\Users\Z\AppData\Local\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe\ffmpeg-8.1.1-full_build\bin\ffmpeg.exe` |
| NVENC | 可用（`h264_nvenc`），4090 可走硬件编码 |
| Edge | **已装** `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe` |
| Chrome | 已装（备用）`C:\Program Files\Google\Chrome\Application\chrome.exe` |
| 游戏 | `D:\Genshin Impact\Genshin Impact Game\YuanShen.exe` 存在 |
| 显示器 | 物理 3840×2560，Windows 缩放 **150%**（这会影响 `--window-size` 的含义，见 8.2） |
| ⚠️ 端口冲突 | `0.0.0.0:8765` 被 **百度输入法 `BaiduPinyin.exe`** 占用，且它只接连接不回 HTTP —— 见 8.1 |

> ffmpeg 的安装方式（本机没装时才需要）：
> ```bat
> winget install --id Gyan.FFmpeg -e --source winget
> ```
> 或者从 <https://www.gyan.dev/ffmpeg/builds/> 下 `ffmpeg-release-full.7z`，
> 解压成 `D:\ai\ffmpeg\bin\ffmpeg.exe`（脚本会自动认这个位置）。
> **必须是 full build**：某些精简版没有 `libx264`/`gdigrab`。
> 验证：`ffmpeg -version` 能出版本号即可。

---

## 3. 快速开始（三步）

```bat
:: 1) 覆盖层浏览器（默认 windowed，1920x1080 @ 0,0）
D:\ai\lumine2-live\scripts\start_overlay_browser.bat

:: 2) 摆窗口：游戏挪到屏幕外，覆盖层压成无边框 1080p
powershell -NoProfile -ExecutionPolicy Bypass -File D:\ai\lumine2-live\scripts\layout_windows.ps1

:: 3) 推流（BILI_RTMP_URL 先设好）
D:\ai\lumine2-live\scripts\push_bilibili.bat
```

正式开播前，**先做一次离线自检**（不联网、不需要推流码）：

```bat
D:\ai\lumine2-live\scripts\push_bilibili_test.bat
:: 生成 scripts\record_test.flv（10 秒），并打印 ffmpeg 日志
:: 用 PotPlayer / VLC / mpv 播这个文件，确认"节目画面"就是你要推出去的样子
```

---

## 4. 开播前准备

### 4.1 B 站侧

1. **实名认证**：B 站账号必须完成实名（身份证），并满足平台对开播的年龄/信用要求。
2. **开通直播权限**：进入 <https://link.bilibili.com/p/center/index> →「我的直播间」，
   按引导完成开播权限申请（首次开播可能需要人脸/手机验证）。
3. **拿推流地址**：「我的直播间」→「开播设置」（或「推流设置」）→ 选择
   **「第三方推流 / 获取推流码」**，页面会给出：
   - **推流地址**（形如 `rtmp://push.bilibili.com/live/....?key=...`，也可能给 `rtmps://`）
   - **推流密钥 / 完整地址**（两段拼起来才是完整 URL）
   把完整 URL 存进环境变量（**不要写进脚本文件**）：
   ```bat
   setx BILI_RTMP_URL "rtmp://push.bilibili.com/live/xxxx?key=yyyyyyyy"
   ```
   `setx` 之后**要新开一个 CMD 窗口**才生效。临时用（只对当前窗口）：
   ```bat
   set "BILI_RTMP_URL=rtmp://...?key=..."
   ```
4. **选分区**：游戏 → 原神；填标题和封面。
5. **注意**：B 站官方直播客户端和第三方推流**二选一**，不要同时推同一个直播间。

### 4.2 页面标题（关键约定）

`layout_windows.ps1` 靠窗口标题找覆盖层窗口，而 Chromium **没有 `--title` 参数**，
`--app=<url>` 打开的窗口标题**就等于页面的 `<title>`**。

所以覆盖层页面的 HTML 必须写：

```html
<title>Lumine2 Live</title>
```

> 已实测确认：Edge `--app` 窗口的标题 = 页面 `<title>`，窗口类名 `Chrome_WidgetWin_1`。
> 如果你改了标题，记得同步改布局脚本的 `-OverlayTitle` 参数，否则找不到窗口（退出码 2）。

### 4.3 游戏侧

- 游戏内显示模式设成 **「窗口化」** 或 **「无边框窗口」**，**不要独占全屏**
  （独占全屏下 `SetWindowPos` 会被游戏覆盖，抓屏也可能黑屏）。
- 分辨率按 1280×720 渲染（配合覆盖层放大），或按你的方案设。
- 布局脚本只能移动/改尺寸窗口，**管不了游戏内部的显示模式**，这一步必须手动设一次。

---

## 5. 启动顺序与验证

| 步骤 | 命令 | 成功标志 |
|---|---|---|
| ① 起服务 | 按你项目的方式启动 FastAPI（`http://127.0.0.1:<port>/`） | 浏览器能打开覆盖层页面 |
| ② 起游戏 | 双击 `YuanShen.exe`，进游戏，设窗口化 | 游戏窗口出现 |
| ③ 起覆盖层 | `start_overlay_browser.bat` | 出现 1920×1080 的页面窗口 |
| ④ 摆窗口 | `layout_windows.ps1` | 打印「全部就位」，退出码 0 |
| ⑤ 离线自检 | `push_bilibili_test.bat` | `record_test.flv` 能正常播放 |
| ⑥ 推流 | `push_bilibili.bat` | ffmpeg 开始出 `frame= ... fps=30` |
| ⑦ 看 B 站 | 打开自己的直播间网页 | 有画面、有声音（静音也算有音轨） |

**④ 之后每刷新一次页面，建议重跑一次 ④**：Chromium 重开窗口时边框会回来。

---

## 6. 脚本手册

四个脚本都在 `D:\ai\lumine2-live\scripts\`，全部用 `%~dp0` 推导自身目录，
**双击、右键运行、从任意当前目录调用都不会错**；`.bat` 都先 `chcp 65001` 再输出中文。

### 6.1 `push_bilibili.bat` —— 正式推流

```bat
push_bilibili.bat                       :: 读环境变量 BILI_RTMP_URL
push_bilibili.bat "rtmp://....?key=..."  :: 或直接用参数（注意引号）
```

- 抓屏：`-f gdigrab -offset_x 0 -offset_y 0 -video_size 1920x1080 -framerate 30 -draw_mouse 0`
- 视频：`libx264 -preset veryfast -tune zerolatency -g 50 -keyint_min 50 -sc_threshold 0`
- 码率：`-b:v 6000k -maxrate 6000k -bufsize 12000k`，`-pix_fmt yuv420p -profile:v high -level 4.1`
- 音频：`anullsrc` 垫静音 → `AAC 128k / 48kHz / stereo`（B 站要求必须有音轨）
- 输出：`-f flv -flvflags no_duration_filesize -rtmp_buffer 200 -tcp_nodelay 1`
- 退出码：`0` 正常结束｜`1` 找不到 ffmpeg **或 ffmpeg 报错**｜`2` 没有推流地址
  （实测 ffmpeg 对部分错误会返回 `-22`、`-1330794744` 这类内部 AVERROR，脚本统一归一化成 `1` 返回，
  这样外层 `if errorlevel 1` 才能可靠判断失败——cmd 的 `if errorlevel` 对负数不生效）

> `-rtmp_buffer 200` 是延迟关键：ffmpeg 这个参数**默认 3000ms**，不改的话光这一项就吃掉 3 秒。
> 家宽抖动大可以调到 `500~1000`（脚本顶部 `RTMP_BUFFER` 变量）。
> `-flvflags no_duration_filesize` 避免直播结束时 muxer 回头改文件头导致报错。

### 6.2 `push_bilibili_test.bat` —— 离线自检

```bat
push_bilibili_test.bat
```

录 10 秒到 `scripts\record_test.flv`（同样参数、同样 1920×1080/H.264/AAC），
然后 **打印这 10 秒的 ffmpeg 日志**，并用 `ffmpeg -i` 回读确认码流。
不联网、不需要推流码、不碰 B 站。退出码：`0` 通过｜`1` 缺 ffmpeg｜`3` 录制失败。

### 6.3 `layout_windows.ps1` —— 窗口布局

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File D:\ai\lumine2-live\scripts\layout_windows.ps1
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `-GameW` `-GameH` | 1280 / 720 | 游戏窗口尺寸 |
| `-GameX` `-GameY` | 2600 / 0 | 游戏窗口位置（放到捕获区外，不抢焦点） |
| `-OverlayTitle` | `Lumine2 Live` | 按标题子串找浏览器窗口 |
| `-OverlayW/H/X/Y` | 1920/1080/0/0 | 覆盖层目标几何 |
| `-Upscale` | 关 | 见下 |
| `-SkipGame` `-SkipOverlay` | 关 | 只处理其中一个 |
| `-WhatIf` | 关 | 只打印计划，**不改任何窗口**（自检用） |

**两种放置模式（这两个模式的区别是刻意设计的）**：

- **默认**：先把本进程设为 Per-Monitor-V2 DPI 感知（**坐标 = 物理像素**），
  再把游戏窗口的**客户区**调成 `GameW×GameH`（外框略大，含标题栏）。
- **`-Upscale`**：**完全不调用任何 DPI API**（按需求"1280×720 之外不要再改 DPI"），
  游戏窗口的**外框**就是 `GameW×GameH`，即 1280×720 原样交给页面去放大。

行为细节：
- 游戏：`SW_RESTORE` → 窗口化 → `SetWindowPos(... SWP_NOACTIVATE|SWP_NOZORDER|SWP_FRAMECHANGED|SWP_SHOWWINDOW)`
  → `ShowWindow(SW_SHOWNOACTIVATE)`，**不抢焦点**。
- 覆盖层：去掉 `WS_CAPTION|WS_THICKFRAME|WS_SYSMENU|WS_MINIMIZEBOX|WS_MAXIMIZEBOX`、加 `WS_POPUP`，
  再 `SetWindowPos` 到 0,0 1920×1080。实测改完 style = `0x96000000`（POPUP，无边框）。
- **幂等**：重复执行结果一致、不报错；跑完会回读 `GetWindowRect` 并打印实际落点，不一致会 `[WARN]`。
- 找不到窗口：`[ERR]` + 明确提示 + **退出码 2**。
- `-WhatIf`：**恒返回 0**（纯 dry-run 自检），但会明确告诉你"真实运行会以 2 结束"。
- 游戏进程名认 `YuanShen.exe` / `GenshinImpact.exe`；进程名对不上时还会按
  `UnityWndClass` / `GenshinImpact` 等窗口类兜底找一次。

### 6.4 `start_overlay_browser.bat` —— 起覆盖层浏览器

```bat
start_overlay_browser.bat                              :: 1920x1080 @ 0,0 (windowed)
start_overlay_browser.bat "" kiosk                     :: kiosk 全屏（仅 1080p 桌面可用）
start_overlay_browser.bat "" fullscreen                :: 浏览器全屏（限制同上）
start_overlay_browser.bat "http://127.0.0.1:9000/"     :: 换地址/换端口
start_overlay_browser.bat "" windowed print            :: 自检：只打印命令行，不开窗口
```

- 浏览器：优先 Edge（`%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe`
  → `%ProgramFiles%`），找不到退回 Chrome（三处常见路径）。
- 独立配置目录：`%LOCALAPPDATA%\lumine2-live\browser`，**不污染日常浏览器配置**。
- 给的是 `--app=<url>`（不是普通标签页），所以没有地址栏、标题取自页面 `<title>`。
- 带 `--force-device-scale-factor=1`：让 1 CSS px = 1 物理 px，1080p 页面对齐 1080p 捕获（见 8.2）。
- 启动前会 TCP 探一下 127.0.0.1:8765，不通就给 `[WARN]`（不阻断，服务起来后按 F5 即可）。
- 退出码：`0` 已启动｜`1` 找不到浏览器/建不了配置目录。

---

## 7. OBS 备选方案（可选）

只在"想要导播台、想加摄像头/贴片/多场景"时才需要，**日常直推不需要 OBS**。

1. 装 OBS（本项目**不**代为安装）。
2. **场景**：只加一个 **「浏览器」源**
   - URL：`http://127.0.0.1:8765/`
   - 宽 **1920**、高 **1080**
   - 勾「使用自定义帧率」→ **30**
   - 取消勾选「场景激活时刷新浏览器」（避免闪黑）
   - 位置 (0,0)，铺满画布
3. **音频**：加 **「音频输出采集」**（桌面音频，即游戏/页面声音）；
   若只想静音，就保持无音频源 —— 但记住 **B 站要求有音轨**，OBS 的"静音输出"仍会推 AAC 音轨，
   这一点 OBS 比 ffmpeg 省事。
4. **输出（设置 → 输出 → 输出模式 = 高级）**，与直推保持同一档参数：
   - 编码器：`x264`（CPU）或 `NVENC H.264`（4090 推荐，几乎不占 CPU）
   - 速率控制：**CBR**，比特率 **6000 Kbps**
   - 关键帧间隔：**2 秒**（≈ 30fps 下 60 帧，与直推的 `-g 50` 同一量级）
   - 预设：`veryfast`；Profile：`high`
5. **把延迟压到最低**（OBS 里**没有**叫"纳秒级延迟"的开关，网传那个说法是误传；
   最接近的就是下面这几项）：
   - x264 选项（设置 → 输出 → 高级 → x264 选项）填：
     ```
     tune=zerolatency bframes=0
     ```
     等价于直推脚本里的 `-tune zerolatency`（关 B 帧、关 lookahead）。
   - 设置 → 高级 → 网络：勾选**「启用新的网络代码」**，关闭「动态改变比特率」
   - 设置 → 输出 → 录像：关闭「自动重连」以外的一切缓冲选项
   - 直播服务选「自定义」，服务器 + 串流密钥照填
6. **画面输出**：用 OBS 的「全屏投影预览」投到副屏，或直接把 OBS 窗口置顶；
   **别另外再开一个浏览器窗口**，否则屏幕区域里会同时出现两份画面。

> OBS 相比 ffmpeg 直推：多一层合成 + 内部队列，通常多 1~2 帧（30~70ms）。
> 好处是有导播能力，坏处是多一个故障点。

---

## 8. 三个务必先看的坑（本次实测发现）

### 8.1 `8765` 端口可能被别的软件占了

本机实测：

```
TCP    0.0.0.0:8765    LISTENING    24592   ← BaiduPinyin.exe（百度输入法）
```

它**接受 TCP 连接但永远不回 HTTP**，所以表现是"curl 卡住不返回"，而不是"连接被拒绝"。
后果：FastAPI 绑 8765 会失败，或者浏览器打开页面永远转圈。

排查与处理：

```bat
:: 看谁占了 8765
netstat -ano | findstr :8765
:: 查 PID 是谁
tasklist /FI "PID eq <上面的PID>"

:: 测一下到底通不通（能连上但没响应 = 被非 HTTP 服务占着）
curl -s -m 3 -o nul -w "%%{http_code}" http://127.0.0.1:8765/
```

处理办法（三选一）：
1. 关掉/退出占用程序（百度输入法可以在设置里关掉相关服务）；
2. **把服务换到别的端口**（推荐，例如 `8766`），然后
   `start_overlay_browser.bat "http://127.0.0.1:8766/"`；
3. 让 FastAPI 绑到 `0.0.0.0` 之外的另一个端口也行 —— 关键是**推流脚本不关心端口**，
   只有浏览器 URL 需要跟着改。

### 8.2 Windows 缩放 ≠ 100% 时，`--window-size` 不是物理像素

- Chromium 的 `--window-size=1920,1080` 默认按**逻辑像素（DIP）**算。
  缩放 150% 时，窗口会变成 **2880×1620 物理像素** —— 而 gdigrab 抓的是物理像素，
  你抓 1920×1080 就会把画面裁掉一块。
- 本机实测：加 `--force-device-scale-factor=1` 后，`--window-size=1920,1080`
  得到的正好是 **1920×1080 物理像素**，`layout_windows.ps1` 回读也确认是 1920×1080。
- 另外 `layout_windows.ps1` 是 **DPI 感知**进程，它下发的坐标就是物理像素；
  而 `-WhatIf` 为了"不改任何东西"不设 DPI 感知，所以在 150% 缩放下
  `-WhatIf` 打印的坐标是**逻辑坐标**（看起来会是 1280×720 这种缩放后的值），这是正常的。

> 结论：**覆盖层窗口最终一定要由 `layout_windows.ps1` 校准成 0,0 1920×1080**，
> 不要指望 `--window-size` 或 kiosk 自己就是对的。

### 8.3 `--kiosk` 会把窗口拉回全屏，布局脚本压不住

实测：在 3840×2560 的桌面上用 `--kiosk` 开窗口，窗口铺满 **3840×2560**；
再跑 `layout_windows.ps1` 强制 1920×1080，**Chromium 立刻拉回全屏**（脚本打印 `[WARN]`）。
而 `windowed` 模式（不带 kiosk）下，布局脚本设成 1920×1080 无边框后
**5 秒后回读仍是 (0,0) 1920×1080**，稳定。

所以脚本默认改成了 `windowed`：

| 你的桌面分辨率 | 建议 |
|---|---|
| 正好 1920×1080 | kiosk 也行（`... "" kiosk`），结果等价 |
| 2K / 4K / 带缩放 | **必须**用默认 windowed + `layout_windows.ps1` |

---

## 9. 延迟预期（无 OBS 直推）

先说结论：**到 B 站接收端 ≈ 0.25~0.5 秒；观众在网页上看到 ≈ 3~6 秒。**
秒级延迟的大头在平台侧，不在你这台机器。

| 环节 | 典型值 | 说明 |
|---|---|---|
| 页面渲染 | 16~33 ms | 30fps，一帧 |
| `gdigrab` 抓帧 | 0~33 ms | 跟着桌面刷新对齐 |
| `libx264 veryfast + zerolatency` (4090) | 5~15 ms | 无 B 帧、无 lookahead，不攒帧 |
| `-rtmp_buffer 200` 发送缓冲 | 200 ms | ffmpeg 默认 3000ms，这里已压到 200 |
| 上行网络到 B 站 ingest | 5~40 ms | 同城/优质家宽 |
| **小计：到 B 站接收** | **≈ 0.25~0.45 s** | 可控部分 |
| B 站服务端转码 + 分发 | 1.5~3 s | 平台侧，**不可控** |
| 观众端播放器缓冲 | 1~3 s | B 站网页播放器默认；观众开"低延迟"会小一些 |
| **合计：观众看到** | **≈ 3~6 s** | 以平台实测为准 |

几个校准认知的点：

- **"无 OBS"省的是几十毫秒，不是几秒。** OBS 多一层合成和内部队列，通常多 1~2 帧
  （30~70ms）。真正让你觉得"慢半拍"的是 B 站转码分发 + 观众端缓冲。
- `-bufsize 12000k` 在 6000k 码率下是 **2 秒**的抖动缓冲。网络干净时 x264 不会填满它，
  但拥塞时会用掉一部分，极端情况下额外加几百毫秒。想要更激进可以降到 `6000k`。
- **4090 上可以换 NVENC** 进一步省 CPU（`libx264` 1080p30 其实已经够用）：
  ```bat
  -c:v h264_nvenc -preset p1 -tune ll -rc cbr -b:v 6000k -maxrate 6000k -bufsize 12000k -g 50
  ```
  但注意 NVENC 的码率控制不如 x264 精确，画面剧烈运动时码率波动更大。
- 想验证本地这一段的真实延迟：`push_bilibili_test.bat` 录出来的 `record_test.flv`
  是"真实时间"贴合的（日志里 `speed=1x`、`time≈elapsed`），说明这条链**不积压、不丢帧**。

---

## 10. 常见问题

### 10.1 推出去是黑屏

按这个顺序查：

1. **覆盖层真的在 0,0 1920×1080 吗？** 跑
   `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\layout_windows.ps1 -WhatIf -SkipGame`
   看它回读的 overlay 坐标/尺寸。不是 1920×1080 就说明 kiosk 拉了全屏（见 8.3）或缩放问题（见 8.2）。
2. **是不是抓错了区域？** 推流抓的是**物理像素**的左上 1920×1080。显示器不是 1080p 且没做
   8.2 的处理时，画面就是被裁/被压的。
3. **kiosk / 独占全屏**：kiosk 在不同分辨率下会铺满整屏；游戏用独占全屏时也常抓不到。
4. **本地先自检**：`push_bilibili_test.bat` 录 10 秒，直接播 `record_test.flv`。
   录出来是黑屏 → 问题在抓屏/窗口，不在 B 站；录出来正常 → 问题在 B 站侧（分区/审核/推流地址）。
5. **无桌面会话抓不到**：RDP 断开、锁屏、服务账户、无头环境都拿不到桌面，`gdigrab` 会失败或全黑。

### 10.2 卡顿 / 花屏 / 掉帧

| 现象 | 原因 | 处理 |
|---|---|---|
| 观众端卡成幻灯片 | 上行带宽不够（6000k 需要**稳定** 8Mbps 以上上行） | 降到 `-b:v 4000k -maxrate 4000k`；或换 NVENC；或用有线网 |
| 帧率上不去（fps < 30） | CPU 被游戏/模型吃满 | 换 `h264_nvenc`（4090 硬编，几乎不占 CPU）；`-preset ultrafast`；降到 25fps |
| 画面糊 + 大块马赛克 | 码率给低了 / 场景太复杂 | `-b:v 8000k`（上行够的话）；`-preset faster` |
| 偶发花屏 | 丢包 + 码率超了上行 | 加 `-bufsize 6000k` 收紧；`RTMP_BUFFER` 提到 500~1000 |
| 日志刷 `Thread message queue blocking` | 抓屏线程积压 | 已经是 `-thread_queue_size 512`；再加大到 `1024`，或降 fps |
| 直接报 401/403 | 推流地址/密钥错、过期，或没开播 | 回直播中心重新拿地址；确认直播间是"已开播"状态 |
| 连接超时 | 网络/Firewall/代理 | 关掉系统代理（`HTTP_PROXY` 会影响 rtmp 连接）；换网络试 |

### 10.3 音画不同步

- **本方案用的是 `anullsrc` 纯静音垫轨，只有一个无限长的静音源，理论上不可能不同步。**
  如果你听到"声音慢半拍"，那说明你接的是**真实音频**（dshow 桌面采集等），
  这类采集有几百毫秒的驱动延迟，需要补偿：
  ```bat
  :: 音频采集比画面早/晚 N 秒时，用 -itsoffset 调
  -itsoffset 0.3 -f dshow -i audio="立体声混音 (Realtek)"
  ```
- B 站侧也会做一次对齐/转码，观众端偶尔出现几百毫秒漂移属正常，刷新播放器通常能恢复。
- 想稳一点就在 OBS 里做（OBS 有音视频同步补偿），或者干脆保持纯静音 + 页面自己出声音
  （页面里的声音会跟着画面一起被 `gdigrab` 之外的音频源采到，注意别双份）。

### 10.4 `layout_windows.ps1` 返回 2 / 找不到窗口

- **游戏**：进程没起，或起在加载界面还没出窗口（等几秒重跑）；或显示模式是独占全屏
  （先在游戏里改窗口化）；或进程名不是 `YuanShen.exe`/`GenshinImpact.exe`
  （脚本有 Unity 窗口类兜底，但仍可能被别的 Unity 程序干扰 —— 那样就手动对齐）。
- **覆盖层**：页面 `<title>` 不是 `Lumine2 Live`（见 4.2）；或浏览器根本没起来；
  或标题被页面里的 JS 动态改了。
- 用 `-WhatIf` 先看它到底"看到了什么窗口"，输出里会打印每个候选窗口的
  句柄/pid/类名/标题/rect，非常好定位。

### 10.5 推流断了不会自动重连

ffmpeg 没有输出侧重连。想要"断了自动续"，用外层循环：

```bat
:retry
D:\ai\lumine2-live\scripts\push_bilibili.bat
if errorlevel 1 (
  echo [WARN] 推流中断，10 秒后重试
  timeout /t 10 /nobreak >nul
  goto retry
)
```

注意：重连前请确认直播间还在开播状态，否则会一直 403。

### 10.6 我只想推游戏窗口，不推整屏

`gdigrab` 也支持按窗口标题抓：

```bat
-f gdigrab -i title=原神
```

但本项目的链路**不需要**这样（覆盖层已经把游戏嵌进去了），而且窗口抓取在窗口被遮挡时会
抓到黑块，稳妥起见还是抓固定区域。

---

## 11. 文件清单

```
D:\ai\lumine2-live\
├─ scripts\
│  ├─ push_bilibili.bat          正式推流（ffmpeg → B 站 RTMP）
│  ├─ push_bilibili_test.bat     离线自检（录 10s 到 record_test.flv）
│  ├─ layout_windows.ps1         窗口布局（Win32 / Add-Type 内联 C#）
│  ├─ start_overlay_browser.bat  起 Edge/Chrome 覆盖层窗口
│  ├─ record_test.flv            ← 跑 push_bilibili_test.bat 后生成（可删）
│  └─ record_test.log            ← 同上（可删）
└─ docs\
   └─ STREAMING.md               本文件
```

> 本套脚本**不碰** `live\`、`web\`、`vendor\` 目录，也不读写你的推流密钥以外的任何凭据。

---

## 12. 验收自检命令（复制粘贴即可）

```bat
:: A) 窗口布局 dry-run：只打印计划，不改窗口，恒返回 0
powershell -NoProfile -ExecutionPolicy Bypass -File D:\ai\lumine2-live\scripts\layout_windows.ps1 -WhatIf

:: B) 浏览器命令行 dry-run：只打印将要执行的命令，不开窗口
D:\ai\lumine2-live\scripts\start_overlay_browser.bat "" windowed print

:: C) ffmpeg 离线自检：录 10 秒 + 打印日志 + 回读码流，返回 0 即通过
D:\ai\lumine2-live\scripts\push_bilibili_test.bat

:: D) 推流脚本的错误分支（不联网）
set "BILI_RTMP_URL="
D:\ai\lumine2-live\scripts\push_bilibili.bat
::  → 打印"没有拿到 B 站推流地址"并以退出码 2 结束
```

期望：A/B 返回 `0`；C 返回 `0` 且 `record_test.flv` 里是 `h264 1920x1080 + aac 48000Hz stereo`；
D 返回 `2`。
