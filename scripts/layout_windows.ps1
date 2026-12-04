<#
.SYNOPSIS
    Lumine2 Live 窗口布局：把原神窗口挪到屏幕外，把覆盖层浏览器铺成 0,0 1920x1080 无边框全屏。

.DESCRIPTION
    用 Win32 API（Add-Type 内联 C#）直接操作窗口，不依赖任何第三方模块。
    幂等：重复执行安全，结果一致，不会报错。

    两种放置模式：
      默认        —— 先把本进程设为 Per-Monitor-V2 DPI 感知（坐标 = 物理像素），
                     再把游戏窗口的【客户区】调成 GameW x GameH（外框略大，含标题栏）。
      -Upscale    —— 完全不调用任何 DPI API，游戏窗口【外框】就是 GameW x GameH。
                     适合"游戏按 1280x720 渲染、由覆盖层页面放大到 1080p"的方案。

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\layout_windows.ps1
    # 默认：游戏 1280x720 @ (2600,0)，覆盖层 1920x1080 @ (0,0)

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\layout_windows.ps1 -WhatIf
    # 只打印将要做什么，不改任何窗口（自检用）

.EXAMPLE
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts\layout_windows.ps1 `
        -GameW 1280 -GameH 720 -GameX 2600 -GameY 0 -OverlayTitle "Lumine2 Live" -Upscale

.NOTES
    退出码: 0 成功  1 参数/内部错误  2 找不到目标窗口
#>
[CmdletBinding()]
param(
    [int]    $GameW       = 1280,
    [int]    $GameH       = 720,
    [int]    $GameX       = 2600,
    [int]    $GameY       = 0,
    [string] $OverlayTitle = 'Lumine2',
    [int]    $OverlayW    = 1920,
    [int]    $OverlayH    = 1080,
    [int]    $OverlayX    = 0,
    [int]    $OverlayY    = 0,
    [switch] $Upscale,
    [switch] $SkipGame,
    [switch] $SkipOverlay,
    [switch] $WhatIf
)

$ErrorActionPreference = 'Stop'

# =====================================================================
#  0. 参数守卫
# =====================================================================
if ($GameW -lt 320 -or $GameH -lt 240)  { Write-Host "[ERR] -GameW/-GameH 太小: ${GameW}x${GameH}" -ForegroundColor Red; exit 1 }
if ($OverlayW -lt 640 -or $OverlayH -lt 360){ Write-Host "[ERR] -OverlayW/-OverlayH 太小: ${OverlayW}x${OverlayH}" -ForegroundColor Red; exit 1 }
if ([string]::IsNullOrWhiteSpace($OverlayTitle)) { Write-Host "[ERR] -OverlayTitle 不能为空" -ForegroundColor Red; exit 1 }

$ModeTag = if ($Upscale) { 'Upscale (skips DPI, outer box {0}x{1})' -f $GameW, $GameH } else { 'Normal (Per-Monitor-V2 DPI, client area {0}x{1})' -f $GameW, $GameH }

Write-Host ''
Write-Host '====================================================================' -ForegroundColor DarkCyan
Write-Host '  Lumine2 Live | window layout' -ForegroundColor Cyan
Write-Host '--------------------------------------------------------------------' -ForegroundColor DarkCyan
Write-Host ("  game     : {0}x{1} @ ({2},{3})" -f $GameW, $GameH, $GameX, $GameY)
Write-Host ("  overlay  : '{0}' -> {1}x{2} @ ({3},{4}) borderless fullscreen" -f $OverlayTitle, $OverlayW, $OverlayH, $OverlayX, $OverlayY)
Write-Host ("  mode     : {0}" -f $ModeTag)
if ($WhatIf) { Write-Host '  WHATIF   : dry-run, 不会修改任何窗口' -ForegroundColor Yellow }
Write-Host '====================================================================' -ForegroundColor DarkCyan
Write-Host ''

# =====================================================================
#  1. 内联 C# (C# 5 语法, 兼容 PowerShell 5.1 的 CodeDom 编译器)
#     所有位运算/常量都在 C# 里做, 避免 PowerShell 里 0x80000000 溢出成 Int64
# =====================================================================
$cs = @'
using System;
using System.Text;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public static class LW32
{
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left; public int Top; public int Right; public int Bottom; }

    public const int GWL_STYLE = -16;
    public const int GWL_EXSTYLE = -20;

    public const uint WS_POPUP        = 0x80000000;
    public const uint WS_CAPTION      = 0x00C00000;
    public const uint WS_THICKFRAME   = 0x00040000;
    public const uint WS_SYSMENU      = 0x00080000;
    public const uint WS_MINIMIZEBOX  = 0x00020000;
    public const uint WS_MAXIMIZEBOX  = 0x00010000;
    public const uint WS_OVERLAPPEDWINDOW = 0x00CF0000;

    public const uint SWP_NOSIZE      = 0x0001;
    public const uint SWP_NOMOVE      = 0x0002;
    public const uint SWP_NOZORDER    = 0x0004;
    public const uint SWP_NOACTIVATE  = 0x0010;
    public const uint SWP_FRAMECHANGED= 0x0020;
    public const uint SWP_SHOWWINDOW  = 0x0040;
    public const uint SWP_NOOWNERZORDER = 0x0200;

    public const int SW_HIDE          = 0;
    public const int SW_SHOWNORMAL    = 1;
    public const int SW_SHOWNOACTIVATE= 4;
    public const int SW_SHOW          = 5;
    public const int SW_RESTORE       = 9;

    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

    [DllImport("user32.dll")]
    public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

    [DllImport("user32.dll")]
    public static extern bool IsWindowVisible(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool IsIconic(IntPtr hWnd);

    [DllImport("user32.dll")]
    public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);

    [DllImport("user32.dll")]
    public static extern int GetWindowLong(IntPtr hWnd, int nIndex);

    [DllImport("user32.dll")]
    public static extern int SetWindowLong(IntPtr hWnd, int nIndex, int dwNewLong);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetWindowTextW(IntPtr hWnd, StringBuilder lpString, int nMaxCount);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    public static extern int GetClassNameW(IntPtr hWnd, StringBuilder lpClassName, int nMaxCount);

    [DllImport("user32.dll")]
    public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);

    [DllImport("user32.dll")]
    public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);

    [DllImport("user32.dll")]
    public static extern bool AdjustWindowRectEx(ref RECT lpRect, uint dwStyle, bool bMenu, uint dwExStyle);

    [DllImport("user32.dll")]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr dpiContext);

    // ---------------------------------------------------------------- data
    public class WinInfo
    {
        public IntPtr Handle;
        public string Title = "";
        public string ClassName = "";
        public uint Pid;
        public int Left, Top, Right, Bottom;
        public int Width  { get { return Right - Left; } }
        public int Height { get { return Bottom - Top; } }
        public long Area  { get { return (long)Width * (long)Height; } }
        public string Describe()
        {
            return string.Format("[0x{0:X}] pid={1} class='{2}' title='{3}' rect=({4},{5}) {6}x{7}",
                Handle.ToInt64(), Pid, ClassName, Title, Left, Top, Width, Height);
        }
    }

    // ---------------------------------------------------------------- read
    public static string GetTitle(IntPtr h)
    {
        StringBuilder sb = new StringBuilder(1024);
        GetWindowTextW(h, sb, sb.Capacity);
        return sb.ToString();
    }

    public static string GetClass(IntPtr h)
    {
        StringBuilder sb = new StringBuilder(512);
        GetClassNameW(h, sb, sb.Capacity);
        return sb.ToString();
    }

    public static List<WinInfo> EnumTopLevel()
    {
        List<WinInfo> list = new List<WinInfo>();
        EnumWindows(delegate(IntPtr h, IntPtr l)
        {
            if (!IsWindowVisible(h)) return true;
            WinInfo w = new WinInfo();
            w.Handle = h;
            uint pid; GetWindowThreadProcessId(h, out pid);
            w.Pid = pid;
            w.Title = GetTitle(h);
            w.ClassName = GetClass(h);
            RECT r; GetWindowRect(h, out r);
            w.Left = r.Left; w.Top = r.Top; w.Right = r.Right; w.Bottom = r.Bottom;
            list.Add(w);
            return true;
        }, IntPtr.Zero);
        return list;
    }

    public static WinInfo FindByHandle(IntPtr h)
    {
        if (h == IntPtr.Zero) return null;
        List<WinInfo> all = EnumTopLevel();
        for (int i = 0; i < all.Count; i++) if (all[i].Handle == h) return all[i];
        return null;
    }

    private static bool IsGameClass(string cls)
    {
        if (cls == "UnityWndClass") return true;
        if (cls == "GenshinImpact") return true;
        if (cls.StartsWith("Qt5"))  return true;
        return false;
    }

    // 在给定 pid 集合里挑最像"游戏主窗口"的: 优先 Unity/游戏专用窗口类, 其次面积最大
    public static WinInfo FindGameWindow(int[] pids)
    {
        if (pids == null || pids.Length == 0) return null;
        List<WinInfo> all = EnumTopLevel();
        WinInfo best = null;
        int bestScore = -1;
        for (int i = 0; i < all.Count; i++)
        {
            WinInfo w = all[i];
            bool pidHit = false;
            for (int k = 0; k < pids.Length; k++) if ((int)w.Pid == pids[k]) { pidHit = true; break; }
            if (!pidHit) continue;
            bool gameClass = IsGameClass(w.ClassName);
            if (!gameClass && w.Title.Length == 0) continue;
            int score = (gameClass ? 1000000 : 0) + (int)Math.Min(w.Area / 1000, 900000);
            if (score > bestScore) { bestScore = score; best = w; }
        }
        return best;
    }

    // 兜底: 不管进程叫什么名字, 只要有 Unity/游戏专用窗口类的顶层窗口就认
    public static WinInfo FindByGameClass()
    {
        List<WinInfo> all = EnumTopLevel();
        WinInfo best = null;
        int bestScore = -1;
        for (int i = 0; i < all.Count; i++)
        {
            WinInfo w = all[i];
            if (!IsGameClass(w.ClassName)) continue;
            if (w.Area < 10000) continue;
            int score = (int)Math.Min(w.Area / 1000, 900000);
            if (score > bestScore) { bestScore = score; best = w; }
        }
        return best;
    }

    // 按标题子串找浏览器窗口, 优先 Chromium 的窗口类
    public static WinInfo FindByTitle(string substring)
    {
        if (substring == null || substring.Length == 0) return null;
        List<WinInfo> all = EnumTopLevel();
        WinInfo best = null;
        int bestScore = -1;
        for (int i = 0; i < all.Count; i++)
        {
            WinInfo w = all[i];
            if (w.Title.IndexOf(substring, StringComparison.OrdinalIgnoreCase) < 0) continue;
            int score = (int)Math.Min(w.Area / 1000, 900000);
            if (w.ClassName == "Chrome_WidgetWin_1") score += 1000000;
            else if (w.ClassName == "Chrome_WidgetWin_0") score += 900000;
            if (score > bestScore) { bestScore = score; best = w; }
        }
        return best;
    }

    // ---------------------------------------------------------------- DPI
    // -4 = DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2, -3 = PER_MONITOR_AWARE
    // 返回 0=失败 3/4=已生效的上下文值 (调用前已有上下文时也返回 true)
    public static int EnablePerMonitorDpi(int ctx)
    {
        try
        {
            if (SetProcessDpiAwarenessContext(new IntPtr(ctx))) return ctx;
        }
        catch (Exception) { }
        return 0;
    }

    // ---------------------------------------------------------------- write
    public static void SetBorderless(IntPtr h, bool borderless)
    {
        int style = GetWindowLong(h, GWL_STYLE);
        if (borderless)
        {
            style = (int)(((uint)style) & ~(WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX));
            style = (int)(((uint)style) | WS_POPUP);
        }
        else
        {
            style = (int)(((uint)style) & ~WS_POPUP);
            style = (int)(((uint)style) | (WS_CAPTION | WS_THICKFRAME | WS_SYSMENU | WS_MINIMIZEBOX | WS_MAXIMIZEBOX));
        }
        SetWindowLong(h, GWL_STYLE, style);
    }

    // 客户区 = w x h 时, 外框需要多大 (不含菜单)
    public static int[] ClientToWindowSize(int w, int h)
    {
        RECT r = new RECT();
        r.Left = 0; r.Top = 0; r.Right = w; r.Bottom = h;
        AdjustWindowRectEx(ref r, WS_OVERLAPPEDWINDOW, false, 0);
        return new int[] { r.Right - r.Left, r.Bottom - r.Top };
    }

    // 把窗口放到 x,y 尺寸 w x h; 不激活、不抢焦点
    public static bool PlaceNoActivate(IntPtr h, int x, int y, int w, int hgt)
    {
        return SetWindowPos(h, IntPtr.Zero, x, y, w, hgt,
            SWP_NOACTIVATE | SWP_NOZORDER | SWP_NOOWNERZORDER | SWP_FRAMECHANGED | SWP_SHOWWINDOW);
    }

    // 从最大化/最小化状态恢复成普通窗口 (窗口化)
    public static void RestoreWindowed(IntPtr h)
    {
        if (IsIconic(h)) ShowWindow(h, SW_RESTORE);
        ShowWindow(h, SW_SHOWNORMAL);
    }

    public static void ShowNoActivate(IntPtr h)
    {
        ShowWindow(h, SW_SHOWNOACTIVATE);
    }

    public static void ShowNormalWindow(IntPtr h)
    {
        ShowWindow(h, SW_SHOW);
    }
}
'@

try {
    if (-not ('LW32' -as [type])) {
        Add-Type -TypeDefinition $cs -Language CSharp -ErrorAction Stop
    }
}
catch {
    Write-Host "[ERR] 编译内联 Win32 封装失败: $($_.Exception.Message)" -ForegroundColor Red
    exit 1
}

# =====================================================================
#  2. DPI 感知（-Upscale 时一律跳过，按需求"不要再改 DPI"）
# =====================================================================
function Write-Plan([string]$text) {
    if ($WhatIf) { Write-Host "  [WHATIF] $text" -ForegroundColor Yellow }
    else         { Write-Host "  [DO]     $text" -ForegroundColor Green }
}

if ($Upscale) {
    Write-Host '  [DPI]    -Upscale: 跳过所有 DPI 调用, 沿用当前进程/系统 DPI 设置' -ForegroundColor DarkGray
}
elseif ($WhatIf) {
    Write-Host '  [DPI]    -WhatIf: 不调用 SetProcessDpiAwarenessContext' -ForegroundColor DarkGray
}
else {
    $dpiCtx = [LW32]::EnablePerMonitorDpi(-4)
    if ($dpiCtx -eq 0) { $dpiCtx = [LW32]::EnablePerMonitorDpi(-3) }
    if ($dpiCtx -ne 0) {
        Write-Host ("  [DPI]    Per-Monitor aware (context={0})" -f $dpiCtx) -ForegroundColor DarkGray
    } else {
        Write-Host '  [DPI]    DPI API 不可用, 按系统默认缩放下发坐标' -ForegroundColor DarkYellow
    }
}

# =====================================================================
#  3. 找游戏窗口
# =====================================================================
$gameProcs = @()
foreach ($n in @('YuanShen', 'GenshinImpact')) {
    $gameProcs += @(Get-Process -Name $n -ErrorAction SilentlyContinue)
}

$gameInfo = $null
$gameProc = $null

if (-not $SkipGame) {
    if ($gameProcs.Count -eq 0) {
        # 退路 1: 进程名对不上(国际版/启动器改名), 直接按 Unity 游戏窗口类找
        $gameInfo = [LW32]::FindByGameClass()
        if ($gameInfo) {
            Write-Host '  [GAME]   没匹配到进程名, 但按窗口类抓到了游戏窗口:' -ForegroundColor Yellow
            Write-Host ("           {0}" -f $gameInfo.Describe()) -ForegroundColor DarkGray
            $p = Get-Process -Id ([int]$gameInfo.Pid) -ErrorAction SilentlyContinue
            if ($p) { $gameProc = $p }
        } else {
            Write-Host '  [GAME]   进程 YuanShen.exe / GenshinImpact.exe 都没在跑, 也没找到 Unity 游戏窗口' -ForegroundColor Yellow
        }
    }
    else {
        $pids = @($gameProcs | ForEach-Object { $_.Id })
        $gameInfo = [LW32]::FindGameWindow([int[]]$pids)

        if (-not $gameInfo) {
            # 退路 1: 进程活着但没可见主窗口(加载中) -> 再按窗口类扫一遍
            $gameInfo = [LW32]::FindByGameClass()

            # 退路 2: 用 .NET 的 MainWindowHandle
            if (-not $gameInfo) {
                foreach ($p in $gameProcs) {
                    if ($p.MainWindowHandle -ne [IntPtr]::Zero) {
                        $gameInfo = [LW32]::FindByHandle($p.MainWindowHandle)
                        if (-not $gameInfo) {
                            $gameInfo = New-Object LW32+WinInfo
                            $gameInfo.Handle = $p.MainWindowHandle
                            $gameInfo.Pid    = [uint32]$p.Id
                            $gameInfo.Title  = $p.MainWindowTitle
                            $gameInfo.ClassName = [LW32]::GetClass($p.MainWindowHandle)
                        }
                        break
                    }
                }
            }
        }

        if ($gameInfo) {
            $gameProc = $gameProcs | Where-Object { $_.Id -eq [int]$gameInfo.Pid } | Select-Object -First 1
            Write-Host ("  [GAME]   {0}" -f $gameInfo.Describe()) -ForegroundColor DarkGray
        } else {
            Write-Host ("  [GAME]   找到进程 (pid={0}) 但没找到可见的主窗口（可能还在启动/加载, 或窗口被隐藏）" -f ($pids -join ', ')) -ForegroundColor Yellow
        }
    }
}
else {
    Write-Host '  [GAME]   -SkipGame: 跳过游戏窗口' -ForegroundColor DarkGray
}

# =====================================================================
#  4. 找覆盖层浏览器窗口
# =====================================================================
$overlayInfo = $null
if (-not $SkipOverlay) {
    $overlayInfo = [LW32]::FindByTitle($OverlayTitle)
    if ($overlayInfo) {
        Write-Host ("  [OVERLAY] {0}" -f $overlayInfo.Describe()) -ForegroundColor DarkGray
    } else {
        Write-Host ("  [OVERLAY] 没找到标题包含 '{0}' 的窗口" -f $OverlayTitle) -ForegroundColor Yellow
    }
}
else {
    Write-Host '  [OVERLAY] -SkipOverlay: 跳过覆盖层窗口' -ForegroundColor DarkGray
}

Write-Host ''

# =====================================================================
#  5. 摆放
# =====================================================================
$missing = @()
$changed = @()

# ---- 5a. 游戏 ----
if (-not $SkipGame) {
    if (-not $gameInfo) {
        $missing += 'GAME'
    }
    else {
        $h = $gameInfo.Handle
        if ($Upscale) {
            $winW = $GameW; $winH = $GameH
            Write-Plan ("game window: SW_RESTORE -> 窗口化, 外框 {0}x{1} -> ({2},{3}), 不动 DPI" -f $winW, $winH, $GameX, $GameY)
        } else {
            $wh = [LW32]::ClientToWindowSize($GameW, $GameH)
            $winW = $wh[0]; $winH = $wh[1]
            Write-Plan ("game window: SW_RESTORE -> 窗口化, 客户区 {0}x{1} (外框 {2}x{3}) -> ({4},{5})" -f $GameW, $GameH, $winW, $winH, $GameX, $GameY)
        }
        Write-Plan 'game window: SetWindowPos ... SWP_NOACTIVATE|SWP_NOZORDER|SWP_FRAMECHANGED|SWP_SHOWWINDOW (不抢焦点)'
        Write-Plan 'game window: ShowWindow(SW_SHOWNOACTIVATE)'

        if (-not $WhatIf) {
            [LW32]::RestoreWindowed($h)
            [void][LW32]::PlaceNoActivate($h, $GameX, $GameY, $winW, $winH)
            [LW32]::ShowNoActivate($h)

            $after = [LW32]::FindByHandle($h)
            if ($after) {
                $wantX = $GameX; $wantY = $GameY
                if ($after.Left -eq $wantX -and $after.Top -eq $wantY -and $after.Width -eq $winW -and $after.Height -eq $winH) {
                    Write-Host ("  [OK]     game -> ({0},{1}) {2}x{3}" -f $after.Left, $after.Top, $after.Width, $after.Height) -ForegroundColor Green
                } else {
                    Write-Host ("  [WARN]   game 实际落在 ({0},{1}) {2}x{3}, 与目标 ({4},{5}) {6}x{7} 不一致" -f `
                        $after.Left, $after.Top, $after.Width, $after.Height, $wantX, $wantY, $winW, $winH) -ForegroundColor Yellow
                    Write-Host '           常见原因: 游戏还在独占全屏(先在游戏里改成 窗口化/无边框窗口), 或游戏自身锁定了分辨率' -ForegroundColor Yellow
                }
                $changed += 'GAME'
            }
        }
    }
}

# ---- 5b. 覆盖层 ----
if (-not $SkipOverlay) {
    if (-not $overlayInfo) {
        $missing += 'OVERLAY'
    }
    else {
        $h = $overlayInfo.Handle
        Write-Plan 'overlay: 去掉 WS_CAPTION|WS_THICKFRAME|WS_SYSMENU|WS_MIN|WS_MAX, 加 WS_POPUP (无边框)'
        Write-Plan ("overlay: SetWindowPos ({0},{1}) {2}x{3} + SWP_FRAMECHANGED" -f $OverlayX, $OverlayY, $OverlayW, $OverlayH)
        Write-Plan 'overlay: ShowWindow(SW_SHOW)'

        if (-not $WhatIf) {
            [LW32]::RestoreWindowed($h)
            [LW32]::SetBorderless($h, $true)
            [void][LW32]::PlaceNoActivate($h, $OverlayX, $OverlayY, $OverlayW, $OverlayH)
            [LW32]::ShowNormalWindow($h)

            $after = [LW32]::FindByHandle($h)
            if ($after) {
                if ($after.Left -eq $OverlayX -and $after.Top -eq $OverlayY -and $after.Width -eq $OverlayW -and $after.Height -eq $OverlayH) {
                    Write-Host ("  [OK]     overlay -> ({0},{1}) {2}x{3} borderless" -f $after.Left, $after.Top, $after.Width, $after.Height) -ForegroundColor Green
                } else {
                    Write-Host ("  [WARN]   overlay 实际落在 ({0},{1}) {2}x{3}" -f $after.Left, $after.Top, $after.Width, $after.Height) -ForegroundColor Yellow
                }
                $changed += 'OVERLAY'
            }
        }
    }
}

# =====================================================================
#  6. 收尾
# =====================================================================
Write-Host ''
if ($WhatIf) {
    Write-Host '  WHATIF 结束：以上为计划动作，未修改任何窗口。' -ForegroundColor Yellow
    if ($missing.Count -gt 0) {
        Write-Host ("  警告: 当前没有找到 {0} 窗口；真实运行时本脚本会以退出码 2 结束。" -f ($missing -join ', ')) -ForegroundColor Yellow
        Write-Host '        (dry-run 为了便于自检，仍返回 0)' -ForegroundColor DarkGray
    }
    exit 0
}

if ($missing.Count -gt 0) {
    Write-Host ("[ERR] 找不到窗口: {0}" -f ($missing -join ', ')) -ForegroundColor Red
    Write-Host '' -ForegroundColor Red
    if ($missing -contains 'GAME') {
        Write-Host '  GAME  : 先启动游戏 (D:\Genshin Impact\Genshin Impact Game\YuanShen.exe),' -ForegroundColor Red
        Write-Host '          并在游戏内把显示模式设成「窗口化」或「无边框窗口」，不要用独占全屏。' -ForegroundColor Red
    }
    if ($missing -contains 'OVERLAY') {
        Write-Host ("  OVERLAY: 先跑 start_overlay_browser.bat，确认页面 <title> 是 '{0}'" -f $OverlayTitle) -ForegroundColor Red
        Write-Host '          （Chromium 的 --app 窗口标题取自页面 <title>，没有 --title 参数）' -ForegroundColor Red
    }
    exit 2
}

Write-Host '  全部就位。' -ForegroundColor Green
Write-Host '  下一步: push_bilibili.bat  (或 push_bilibili_test.bat 先做离线自检)' -ForegroundColor DarkGray
Write-Host ''
exit 0
