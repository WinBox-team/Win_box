param([switch]$SelfTest, [switch]$Preview)
$ErrorActionPreference = 'Stop'
$intro = '15 秒后将调用 SID 修改工具，工具将注销当前登录并修改 SID。'
$instructions = @(
    '注销后什么都不要点，也不要手动登录、重启或关机。',
    '请耐心等待系统自动重启，重启完成后再登录。'
)
$warning = '等待重启，什么也不要点！！！'

if ($SelfTest) {
    if ($instructions.Count -ne 2 -or -not $warning.EndsWith('！！！')) { throw 'Invalid notice text.' }
    Write-Output 'SID notice self-test OK'
    exit 0
}

$native = @'
using System;
using System.Runtime.InteropServices;
public static class WinBoxSidNoticeFont {
    [StructLayout(LayoutKind.Sequential)]
    public struct COORD { public short X; public short Y; }
    [StructLayout(LayoutKind.Sequential, CharSet=CharSet.Unicode)]
    public struct FONTINFO {
        public uint cbSize;
        public uint nFont;
        public COORD dwFontSize;
        public int FontFamily;
        public int FontWeight;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst=32)]
        public string FaceName;
    }
    [DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int n);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)]
    static extern bool GetCurrentConsoleFontEx(IntPtr handle, bool maximum, ref FONTINFO info);
    [DllImport("kernel32.dll", CharSet=CharSet.Unicode)]
    static extern bool SetCurrentConsoleFontEx(IntPtr handle, bool maximum, ref FONTINFO info);
    static FONTINFO saved;
    static IntPtr handle;
    static bool changed;
    public static bool Enlarge() {
        handle = GetStdHandle(-11);
        saved = new FONTINFO();
        saved.cbSize = (uint)Marshal.SizeOf(typeof(FONTINFO));
        if (!GetCurrentConsoleFontEx(handle, false, ref saved)) return false;
        FONTINFO enlarged = saved;
        enlarged.dwFontSize.X = 0;
        enlarged.dwFontSize.Y = (short)Math.Max(24, (int)saved.dwFontSize.Y);
        enlarged.FontWeight = 700;
        changed = SetCurrentConsoleFontEx(handle, false, ref enlarged);
        return changed;
    }
    public static void Restore() {
        if (changed) SetCurrentConsoleFontEx(handle, false, ref saved);
        changed = false;
    }
}
'@

$fontReady = $false
$fontLoaded = $false
try {
    if (-not $Preview) {
        try {
            Add-Type -TypeDefinition $native
            $fontLoaded = $true
            $fontReady = [WinBoxSidNoticeFont]::Enlarge()
        } catch {
            Write-Warning ('字号调整不可用，将继续显示彩色提醒和倒计时。原因：' + $_.Exception.Message)
        }
    }
    Write-Host ''
    Write-Host $intro -ForegroundColor White -BackgroundColor Black
    Write-Host '请先保存手头的文件。' -ForegroundColor White -BackgroundColor Black
    Write-Host '重启后请重新登录当前账户。' -ForegroundColor White -BackgroundColor Black
    Write-Host ''
    foreach ($line in $instructions) { Write-Host $line -ForegroundColor Yellow -BackgroundColor Black }
    Write-Host ''
    Write-Host '重要的话说三遍：' -ForegroundColor Yellow -BackgroundColor Black
    for ($i=0; $i -lt 3; $i++) {
        Write-Host ''
        Write-Host $warning -ForegroundColor Yellow -BackgroundColor Black
    }
    Write-Host ''
    if ($Preview) { exit 0 }
    if (-not $fontReady) {
        Write-Host '当前终端不支持自动放大字号，已保留醒目颜色提醒。' -ForegroundColor Yellow
    }
    & "$env:SystemRoot\System32\timeout.exe" /t 15 /nobreak
    if ($LASTEXITCODE -ne 0) { throw 'Countdown did not finish. SID operation was not started.' }
} catch {
    [Console]::Error.WriteLine('SID reminder failed: ' + $_.Exception.Message)
    exit 1
} finally {
    if ($fontLoaded) {
        try { [WinBoxSidNoticeFont]::Restore() } catch {
            Write-Warning ('无法恢复命令窗口字号：' + $_.Exception.Message)
        }
    }
}
exit 0
