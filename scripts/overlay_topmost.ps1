# 让覆盖层窗口置顶显示但不抢焦点
#
# 单屏方案的核心：游戏窗口保持前台（模型按键才打得进去），
# 覆盖层浏览器压在上面显示，但它必须永远不变成前台窗口，
# 否则 SendInput 会打给浏览器而不是游戏。
#
# 用法：
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\overlay_topmost.ps1
#   powershell ... -File scripts\overlay_topmost.ps1 -WindowTitle "Lumine2" -Remove

param(
    [string]$WindowTitle = "Lumine2",
    [string]$GameProcess = "YuanShen",
    [string]$ProcessFilter = "chrome|msedge",
    [switch]$Remove,
    [switch]$Borderless,
    [int]$PosX = 0,
    [int]$PosY = 0,
    [int]$Width = 1920,
    [int]$Height = 1080,
    [switch]$WhatIf
)

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class Nat {
    private delegate bool EnumProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumProc cb, IntPtr lParam);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowTextW(IntPtr h, StringBuilder s, int n);
    [DllImport("user32.dll")] private static extern int GetWindowTextLengthW(IntPtr h);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr h);
    [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int cx, int cy, uint flags);
    [DllImport("user32.dll")] public static extern IntPtr GetWindowLongPtrW(IntPtr h, int index);
    [DllImport("user32.dll")] public static extern IntPtr SetWindowLongPtrW(IntPtr h, int index, IntPtr value);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
    [DllImport("user32.dll")] public static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);

    /// <summary>Windows only lets the foreground process steal focus; a synthetic
    /// ALT press lifts that restriction for the next SetForegroundWindow call.</summary>
    public static bool ForceForeground(IntPtr h) {
        keybd_event(0x12, 0, 0, UIntPtr.Zero);            // ALT down
        bool ok = SetForegroundWindow(h);
        keybd_event(0x12, 0, 2, UIntPtr.Zero);            // ALT up
        if (!ok) { BringWindowToTop(h); ok = SetForegroundWindow(h); }
        return ok;
    }
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h, int cmd);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);

    public const int GWL_EXSTYLE = -20;
    public const int GWL_STYLE = -16;
    public const long WS_CAPTION = 0x00C00000L;
    public const long WS_THICKFRAME = 0x00040000L;
    public const long WS_POPUP = 0x80000000L;
    public const uint SWP_FRAMECHANGED = 0x0020;
    public const long WS_EX_NOACTIVATE = 0x08000000L;
    public const long WS_EX_TOPMOST = 0x00000008L;
    public const uint SWP_NOMOVE = 0x0002, SWP_NOSIZE = 0x0001, SWP_NOACTIVATE = 0x0010, SWP_SHOWWINDOW = 0x0040;

    /// <summary>Visible top-level windows whose title contains the fragment.</summary>
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);

    /// <summary>Process name owning a window, lower case, no extension.</summary>
    public static string ProcName(IntPtr h) {
        uint pid;
        GetWindowThreadProcessId(h, out pid);
        try { return System.Diagnostics.Process.GetProcessById((int)pid).ProcessName.ToLowerInvariant(); }
        catch { return ""; }
    }

    public static string[][] FindByTitle(string fragment, string[] procs) {
        var found = new List<string[]>();
        EnumWindows((h, l) => {
            if (!IsWindowVisible(h)) return true;
            int len = GetWindowTextLengthW(h);
            if (len <= 0) return true;
            var sb = new StringBuilder(len + 2);
            int got = GetWindowTextW(h, sb, sb.Capacity);
            if (got <= 0) return true;
            string title = sb.ToString();
            if (title.IndexOf(fragment, StringComparison.OrdinalIgnoreCase) < 0) return true;
            if (procs != null && procs.Length > 0) {
                string p = ProcName(h);
                bool ok = false;
                foreach (string want in procs) if (p == want) { ok = true; break; }
                if (!ok) return true;
            }
            found.Add(new string[] { h.ToInt64().ToString(), title });
            return true;
        }, IntPtr.Zero);
        return found.ToArray();
    }
}
"@

# 必须声明 DPI 感知：否则 SetWindowPos 把像素当逻辑单位，150% 缩放下 1920 会变成 2866 物理像素
try { [void][Nat]::SetProcessDpiAwarenessContext([IntPtr](-4)) }   # PER_MONITOR_AWARE_V2
catch { [void][Nat]::SetProcessDPIAware() }

$procs = @()
if ($ProcessFilter) { $procs = $ProcessFilter.ToLowerInvariant().Split("|") }
$targets = [Nat]::FindByTitle($WindowTitle, $procs)
if ($targets.Count -eq 0) {
    Write-Host "[错误] 没找到标题包含 '$WindowTitle' 且进程属于 [$ProcessFilter] 的窗口。先启动覆盖层浏览器。" -ForegroundColor Red
    exit 2
}

foreach ($t in $targets) {
    $hwnd = [IntPtr][int64]$t[0]
    $title = $t[1]
    $style = [int64][Nat]::GetWindowLongPtrW($hwnd, [Nat]::GWL_EXSTYLE)
    if ($Remove) {
        $new = $style -band (-bnot ([int64][Nat]::WS_EX_NOACTIVATE -bor [int64][Nat]::WS_EX_TOPMOST))
    } else {
        $new = $style -bor [int64][Nat]::WS_EX_NOACTIVATE -bor [int64][Nat]::WS_EX_TOPMOST
    }
    if ($WhatIf) {
        Write-Host ("[WhatIf] {0}  hwnd={1}  exstyle 0x{2:X8} -> 0x{3:X8}" -f $title, $t[0], $style, $new)
        continue
    }
    [void][Nat]::SetWindowLongPtrW($hwnd, [Nat]::GWL_EXSTYLE, [IntPtr]$new)
    if ($Borderless -and -not $Remove) {
        $styleOld = [int64][Nat]::GetWindowLongPtrW($hwnd, [Nat]::GWL_STYLE)
        $styleNew = ($styleOld -band (-bnot ([int64][Nat]::WS_CAPTION -bor [int64][Nat]::WS_THICKFRAME))) -bor [int64][Nat]::WS_POPUP
        [void][Nat]::SetWindowLongPtrW($hwnd, [Nat]::GWL_STYLE, [IntPtr]$styleNew)
        Write-Host ("[OK] 去边框  style 0x{0:X8} -> 0x{1:X8}" -f $styleOld, $styleNew)
    }
    if (-not $Remove) {
        [void][Nat]::SetWindowPos($hwnd, [IntPtr](-1), $PosX, $PosY, $Width, $Height,
            [Nat]::SWP_NOACTIVATE -bor [Nat]::SWP_SHOWWINDOW -bor [Nat]::SWP_FRAMECHANGED)
        Write-Host ("[OK] 几何 {0},{1} {2}x{3}" -f $PosX, $PosY, $Width, $Height)
    }
    Write-Host ("[OK] {0}  exstyle 0x{1:X8} -> 0x{2:X8}" -f $title, $style, $new)
}

# 把游戏拉回前台，保证模型按键打到游戏里
$game = Get-Process -Name $GameProcess -ErrorAction SilentlyContinue |
        Where-Object { $_.MainWindowHandle -ne 0 } | Select-Object -First 1
if ($game) {
    if ($WhatIf) {
        Write-Host "[WhatIf] 会把 $($game.ProcessName) 设为前台"
    } else {
        [void][Nat]::ShowWindow($game.MainWindowHandle, 9)   # SW_RESTORE
        $ok = [Nat]::ForceForeground($game.MainWindowHandle)
        if ($ok) { Write-Host "[OK] 前台窗口: $($game.ProcessName)" }
        else { Write-Host "[警告] 前台切换被系统拒绝，请手动点一下游戏窗口" -ForegroundColor Yellow }
    }
} else {
    Write-Host "[提示] 没找到进程 $GameProcess，游戏没开？" -ForegroundColor Yellow
}
