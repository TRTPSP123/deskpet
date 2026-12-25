"""K694 Windows 媒体客户端 UI 自动化（PowerShell + UIA + 键盘输入）。

只做三件事：在已登录客户端里找搜索框输入关键词回车、按 UIA 元素顺序点第一条匹配结果、
在详情页点“播放/立即播放”。绝不点击开通会员/付费/购买/登录/下单按钮；失败如实返回。
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import time

_CACHE: dict = {}
_CACHE_TS = 0.0

_PS = r'''
$ErrorActionPreference = "SilentlyContinue"
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch {}
try { $OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
Add-Type -AssemblyName WindowsBase
Add-Type -AssemblyName System.Windows.Forms
Add-Type @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
public static class MediaUI {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint pid);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetWindowText(IntPtr hWnd, StringBuilder sb, int max);
    [DllImport("user32.dll", CharSet=CharSet.Unicode)] public static extern int GetClassName(IntPtr hWnd, StringBuilder sb, int max);
    [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int cmd);
    [DllImport("user32.dll")] public static extern bool ShowWindowAsync(IntPtr hWnd, int cmd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr SetFocus(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
    public static void ForceForeground(IntPtr h) {
        try {
            IntPtr fg = GetForegroundWindow();
            uint pid; uint fgThread = fg == IntPtr.Zero ? 0 : GetWindowThreadProcessId(fg, out pid);
            uint cur = GetCurrentThreadId();
            bool attached = (fgThread != 0 && fgThread != cur && AttachThreadInput(cur, fgThread, true));
            ShowWindowAsync(h, 9);
            SetForegroundWindow(h);
            BringWindowToTop(h);
            if (attached) { AttachThreadInput(cur, fgThread, false); }
        } catch {}
    }
    public static int ForegroundPid() {
        try { IntPtr fg = GetForegroundWindow(); if (fg == IntPtr.Zero) return 0; uint pid; GetWindowThreadProcessId(fg, out pid); return (int)pid; } catch { return 0; }
    }
    [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);
    public static void PressVk(byte vk) {
        keybd_event(vk, 0, 0, UIntPtr.Zero); System.Threading.Thread.Sleep(45);
        keybd_event(vk, 0, 2, UIntPtr.Zero); System.Threading.Thread.Sleep(55);
    }
    public static void CtrlVk(byte vk) {
        keybd_event(0x11, 0, 0, UIntPtr.Zero); System.Threading.Thread.Sleep(45);
        keybd_event(vk, 0, 0, UIntPtr.Zero); System.Threading.Thread.Sleep(45);
        keybd_event(vk, 0, 2, UIntPtr.Zero); System.Threading.Thread.Sleep(55);
        keybd_event(0x11, 0, 2, UIntPtr.Zero); System.Threading.Thread.Sleep(55);
    }
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT r);
    [DllImport("user32.dll")] public static extern bool SetCursorPos(int x, int y);
    [DllImport("user32.dll")] public static extern void mouse_event(uint flags, uint dx, uint dy, uint data, UIntPtr extra);
    [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left, Top, Right, Bottom; }
    public static List<string> FindWindows(int[] pids) {
        var set = new HashSet<int>(pids);
        var outList = new List<string>();
        EnumWindows((h, l) => {
            uint pid; GetWindowThreadProcessId(h, out pid);
            if (set.Contains((int)pid) && IsWindowVisible(h)) {
                var sb = new StringBuilder(512); GetWindowText(h, sb, 512);
                var cb = new StringBuilder(128); GetClassName(h, cb, 128);
                RECT rr; GetWindowRect(h, out rr);
                long area = (long)(rr.Right - rr.Left) * (long)(rr.Bottom - rr.Top);
                // 腾讯视频切到搜索结果/播放页后主窗口标题会变成空，不能再只按“有标题”筛窗口
                if (sb.Length > 0 || area >= 90000) outList.Add(pid + "|" + h.ToInt64() + "|" + cb.ToString() + "|" + sb.ToString());
            }
            return true;
        }, IntPtr.Zero);
        return outList;
    }
    public static void ClickAt(int x, int y) {
        SetCursorPos(x, y); System.Threading.Thread.Sleep(70);
        mouse_event(2,0,0,0,UIntPtr.Zero); System.Threading.Thread.Sleep(60);
        mouse_event(4,0,0,0,UIntPtr.Zero);
    }
    public static void ClickAtMulti(int x, int y, int count) {
        SetCursorPos(x, y); System.Threading.Thread.Sleep(80);
        for (int i = 0; i < Math.Max(1, count); i++) {
            mouse_event(2,0,0,0,UIntPtr.Zero); System.Threading.Thread.Sleep(45);
            mouse_event(4,0,0,0,UIntPtr.Zero); System.Threading.Thread.Sleep(90);
        }
    }
}
"@
try { [void][MediaUI]::SetProcessDPIAware() } catch {}

function Out-Json($obj) {
    $json = $obj | ConvertTo-Json -Depth 6 -Compress
    Write-Output ("<<<JSON>>>" + $json)
}
function Get-Arg([string]$name, [string]$dflt = "") {
    $v = [Environment]::GetEnvironmentVariable("MEDIA_UI_" + $name)
    if ($null -eq $v -or $v -eq "") { return $dflt }
    return $v
}
function Get-Query() {
    $b = Get-Arg "QUERY_B64" ""
    if (-not $b) { return "" }
    return [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($b))
}
function Escape-SendKeys([string]$s) {
    $sb = New-Object Text.StringBuilder
    foreach ($ch in $s.ToCharArray()) {
        $c = [string]$ch
        if ("+^%~()[]{}".Contains($c)) { [void]$sb.Append("{" + $c + "}") } else { [void]$sb.Append($c) }
    }
    return $sb.ToString()
}
$script:ProcNames = @()
$pn = Get-Arg "PROC_NAMES" ""
if ($pn) { $script:ProcNames = $pn.Split(",") | ForEach-Object { $_.Trim() } | Where-Object { $_ } }
$script:Window = $null
function Get-WinInfo() {
    if ($script:WinInfo) { return $script:WinInfo }
    $procs = @()
    foreach ($n in $script:ProcNames) {
        $ps = Get-Process -Name $n -ErrorAction SilentlyContinue
        if ($ps) { $procs += $ps }
    }
    if (-not $procs) { return $null }
    $pids = @($procs | ForEach-Object { [int]$_.Id })
    $wins = [MediaUI]::FindWindows([int[]]$pids)
    if (-not $wins -or $wins.Count -eq 0) { return $null }
    # 选面积最大的主窗口（跳过启动闪屏/阴影窗口）
    $best = $null; $bestArea = -1
    $fallback = $null; $fallbackArea = -1
    foreach ($w in $wins) {
        $parts = $w.Split("|", 4)
        if ($parts.Count -lt 4) { continue }
        $h = [IntPtr][int64]$parts[1]
        $r = New-Object MediaUI+RECT
        [void][MediaUI]::GetWindowRect($h, [ref]$r)
        $area = [Math]::Max(0, $r.Right - $r.Left) * [Math]::Max(0, $r.Bottom - $r.Top)
        $meta = @{ pid = [int]$parts[0]; hwnd = [int64]$parts[1]; cls = $parts[2]; title = $parts[3];
                   left = $r.Left; top = $r.Top; right = $r.Right; bottom = $r.Bottom }
        if ($area -gt $fallbackArea) { $fallbackArea = $area; $fallback = $meta }
        $lowTitle = ([string]$parts[3]).ToLower()
        $lowCls = ([string]$parts[2]).ToLower()
        if ($lowTitle -match "splash" -or $lowCls -match "splash|shadow") { continue }
        if ($area -gt $bestArea) { $bestArea = $area; $best = $meta }
    }
    if (-not $best) { $best = $fallback }
    if (-not $best) { return $null }
    $script:WinInfo = $best
    return $best
}
function Get-TargetWindow() {
    if ($script:Window) { return $script:Window }
    $best = Get-WinInfo
    if (-not $best) { return $null }
    try { $script:Window = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr][int64]$best.hwnd) } catch { $script:Window = $null }
    return $script:Window
}
function Focus-Window() {
    $wi = Get-WinInfo
    if (-not $wi) { return $false }
    # 已经是前台进程时不要重复激活：AppActivate/SetFocus 会把输入框焦点顶掉
    if ([MediaUI]::ForegroundPid() -eq [int]$wi.pid) { Start-Sleep -Milliseconds 120; return $true }
    $h = [IntPtr][int64]$wi.hwnd
    [MediaUI]::ForceForeground($h)
    try { $ws = New-Object -ComObject WScript.Shell; [void]$ws.AppActivate([int]$wi.pid) } catch {}
    Start-Sleep -Milliseconds 420
    return $true
}
$AE = [System.Windows.Automation.AutomationElement]
$TS = [System.Windows.Automation.TreeScope]
$CT = [System.Windows.Automation.ControlType]
function Get-All($root) {
    try {
        return $root.FindAll($TS::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
    } catch { return @() }
}
function Elem-Info($el) {
    try {
        $c = $el.Current
        $r = $c.BoundingRectangle
        return @{ name = [string]$c.Name; type = [string]$c.ControlType.ProgrammaticName; aid = [string]$c.AutomationId;
                  off = [bool]$c.IsOffscreen; en = [bool]$c.IsEnabled;
                  x = [double]$r.X; y = [double]$r.Y; w = [double]$r.Width; h = [double]$r.Height }
    } catch { return $null }
}
function Click-Elem($el) {
    try { $p = $el.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern); $p.Invoke(); return "invoke" } catch {}
    try { $p = $el.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern); $p.Select(); return "select" } catch {}
    try { $p = $el.GetCurrentPattern([System.Windows.Automation.LegacyIAccessiblePattern]::Pattern); $p.DoDefaultAction(); return "legacy" } catch {}
    $info = Elem-Info $el
    if ($info -and $info.w -gt 0 -and $info.h -gt 0) {
        $cx = [int]($info.x + $info.w / 2); $cy = [int]($info.y + $info.h / 2)
        [MediaUI]::ClickAt($cx, $cy)
        return "click"
    }
    return ""
}
function Find-BestEdit() {
    $w = Get-TargetWindow; if (-not $w) { return $null }
    $all = Get-All $w
    $best = $null; $bestScore = -1; $bestInfo = $null
    foreach ($el in $all) {
        $i = Elem-Info $el; if (-not $i) { continue }
        if ($i.off -or -not $i.en -or $i.w -lt 40 -or $i.h -lt 14) { continue }
        $isEdit = ($i.type -like "*Edit*") -or ($i.type -like "*Document*")
        if (-not $isEdit) { continue }
        $txt = ($i.name + " " + $i.aid + " " + $i.type).ToLower()
        $score = 0
        if ($txt -match "搜索|search|搜|查找|关键词|keyword|片名|剧名|歌名|音乐") { $score += 100 }
        if ($i.type -like "*Edit*") { $score += 30 }
        if ($i.w -ge 120 -and $i.h -le 70) { $score += 10 }
        if ($script:WinInfo -and $i.y -le ($script:WinInfo.top + ($script:WinInfo.bottom - $script:WinInfo.top) * 0.45)) { $score += 15 }
        if ($score -gt $bestScore) { $bestScore = $score; $best = $el; $bestInfo = $i }
    }
    return @{ el = $best; info = $bestInfo }
}
function Set-SearchText($editInfo, [string]$q) {
    $el = $editInfo.el
    try {
        [void]$el.SetFocus()
        $vp = $el.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        $vp.SetValue($q)
        Start-Sleep -Milliseconds 180
        [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
        return "value+enter"
    } catch {}
    try {
        [void]$el.SetFocus()
        Start-Sleep -Milliseconds 120
        [System.Windows.Forms.SendKeys]::SendWait("^a")
        [System.Windows.Forms.SendKeys]::SendWait((Escape-SendKeys $q))
        Start-Sleep -Milliseconds 160
        [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
        return "keys+enter"
    } catch { return "" }
}
function Get-BlacklistRegex() {
    return "开通|VIP|会员|付费|购买|充值|续费|包月|特权|优惠券|试用|订单|支付|抢购|预约|安装|升级|登录|注册|广告|下载|最小化|最大化|关闭|设置|首页|收藏|历史|消息|反馈|客服|投屏|清晰度|倍速|音量|全屏|选集|简介|评论|分享|举报"
}
function Collect-Results([string]$q) {
    $w = Get-TargetWindow; if (-not $w) { return @() }
    $all = Get-All $w
    $items = @()
    $wl = 0; $wt = 0; $wr = 1920; $wb = 1080
    if ($script:WinInfo) { $wl = $script:WinInfo.left; $wt = $script:WinInfo.top; $wr = $script:WinInfo.right; $wb = $script:WinInfo.bottom }
    $winW = [Math]::Max(1, $wr - $wl); $winH = [Math]::Max(1, $wb - $wt)
    $qclean = ($q -replace "[《》""'“”\s]", "").ToLower()
    $tokens = @($q -split "\s+" | Where-Object { $_.Length -ge 1 })
    $black = Get-BlacklistRegex
    foreach ($el in $all) {
        $i = Elem-Info $el; if (-not $i) { continue }
        $nm = ($i.name -replace "[\r\n\s]+", " ").Trim()
        if ($nm.Length -lt 2 -or $nm.Length -gt 120) { continue }
        if ($i.off -or -not $i.en -or $i.w -lt 30 -or $i.h -lt 10) { continue }
        if ($i.x -lt $wl -or $i.y -lt ($wt + 55) -or $i.x -gt $wr -or $i.y -gt ($wb - 10)) { continue }
        if ($i.w -gt ($winW * 0.94) -and $i.h -gt ($winH * 0.5)) { continue }
        if ($nm -match $black) { continue }
        $nl = $nm.ToLower()
        $match = $false
        if ($qclean -and $nl.Contains($qclean)) { $match = $true }
        if (-not $match -and $tokens.Count -gt 0) {
            $hit = 0
            foreach ($tk in $tokens) { if ($nl.Contains($tk.ToLower())) { $hit++ } }
            if ($hit -ge [Math]::Max(1, [Math]::Ceiling($tokens.Count / 2))) { $match = $true }
        }
        if (-not $match) { continue }
        $isResType = ($i.type -like "*ListItem*") -or ($i.type -like "*DataItem*") -or ($i.type -like "*Hyperlink*") -or ($i.type -like "*Button*") -or ($i.type -like "*Group*") -or ($i.type -like "*Text*")
        if (-not $isResType) { continue }
        $items += New-Object psobject -Property @{
            el = $el; name = $nm; type = $i.type; x = $i.x; y = $i.y; w = $i.w; h = $i.h
            rank = 0
        }
    }
    # 同位置去重：保留更“可点”的类型或更大元素
    $out = @()
    foreach ($it in ($items | Sort-Object @{Expression={$_.y};Ascending=$true}, @{Expression={$_.x};Ascending=$true}, @{Expression={$_.w};Ascending=$false})) {
        $dup = $false
        foreach ($o in $out) {
            if ([Math]::Abs($o.y - $it.y) -lt 12 -and [Math]::Abs($o.x - $it.x) -lt 40) { $dup = $true; break }
        }
        if (-not $dup) { $out += $it }
    }
    return $out
}
function Find-PlayButton() {
    $w = Get-TargetWindow; if (-not $w) { return $null }
    $all = Get-All $w
    $black = Get-BlacklistRegex
    $best = $null; $bestScore = -1
    $exact = "^(立即播放|开始播放|播放正片|看正片|播放视频|播放mv|播放歌曲|播放|play)$"
    foreach ($el in $all) {
        $i = Elem-Info $el; if (-not $i) { continue }
        if ($i.off -or -not $i.en) { continue }
        $nm = ($i.name -replace "\s+", "").Trim()
        if ($nm.Length -lt 2 -or $nm.Length -gt 16) { continue }
        $nl = $nm.ToLower()
        if ($nl -notmatch "播放|play|看正片") { continue }
        if ($nl -match $black) { continue }
        if ($nl -match "播放列表|播放记录|播放设置|播放速度|连续播放|自动播放|播放全部|播放队列|播放模式|上一|下一") { continue }
        $score = 10
        if ($nl -match $exact) { $score += 100 }
        if ($i.type -like "*Button*") { $score += 40 }
        if ($i.type -like "*Hyperlink*") { $score += 20 }
        if ($i.w -ge 60 -and $i.h -ge 24) { $score += 10 }
        if ($score -gt $bestScore) { $bestScore = $score; $best = $el }
    }
    return $best
}
function Playback-Signals() {
    $sig = @{ pause_button = $false; progress_bar = $false; title = ""; paywall = ""; login = $false; ad = $false }
    $w = Get-TargetWindow; if (-not $w) { return $sig }
    if ($script:WinInfo) { $sig.title = [string]$script:WinInfo.title }
    $all = Get-All $w
    $payHits = 0
    foreach ($el in $all) {
        $i = Elem-Info $el; if (-not $i -or $i.off) { continue }
        $nm = ($i.name -replace "\s+", "")
        if ($nm.Length -eq 0) { continue }
        if ($nm -match "^(暂停|暂停播放)$" -or ($i.type -like "*Button*" -and $nm -match "暂停")) { $sig.pause_button = $true }
        if ($i.type -like "*ProgressBar*" -or $nm -match "进度条|进度") { $sig.progress_bar = $true }
        if ($nm -match "开通会员|会员专享|付费观看|购买会员|开通VIP|升级会员|立即开通|会员已到期|试看结束|购买后观看") { $payHits++; if ($sig.paywall.Length -eq 0) { $sig.paywall = $nm.Substring(0, [Math]::Min(40, $nm.Length)) } }
        if ($nm -match "扫码登录|登录后观看|请先登录|登录/注册|立即登录") { $sig.login = $true }
        if ($nm -match "广告|跳过广告|关闭广告") { $sig.ad = $true }
    }
    $sig.pay_hits = $payHits
    return $sig
}

$action = Get-Arg "ACTION" "status"
$query = Get-Query
$index = [int](Get-Arg "INDEX" "0")
$qdelay = [int](Get-Arg "WAIT_MS" "2200")
$clickX = [int](Get-Arg "X" "0")
$clickY = [int](Get-Arg "Y" "0")
$clickCount = [Math]::Max(1, [int](Get-Arg "CLICKS" "1"))
$pressKey = Get-Arg "KEY" ""

if ($action -eq "windows") {
    $procs = @()
    foreach ($n in $script:ProcNames) { $ps = Get-Process -Name $n -ErrorAction SilentlyContinue; if ($ps) { $procs += $ps } }
    if (-not $procs) { Out-Json @{ ok = $false; running = $false; windows = @() }; exit 0 }
    $pids = @($procs | ForEach-Object { [int]$_.Id })
    $wins = [MediaUI]::FindWindows([int[]]$pids)
    Out-Json @{ ok = $true; running = $true; windows = @($wins) }
    exit 0
}

if (-not (Get-WinInfo)) {
    Out-Json @{ ok = $false; error = "window_not_found"; running = $false }
    exit 0
}

# 输入/按键动作紧跟在上一次点击之后，直接发给当前前台窗口；不要再激活窗口，否则会把搜索框焦点顶掉（腾讯视频实测会卡住）
if ($action -eq "type") {
    # 不用 SendKeys.SendWait：部分 DirectUI 客户端（腾讯视频）在搜索框获得焦点后不立刻泵消息，SendWait 会一直等。
    # 改用 Win32 keybd_event 发送 Ctrl+A / Backspace / Ctrl+V / Enter，不等待目标窗口响应。
    $clipOk = $false
    try { [System.Windows.Forms.Clipboard]::SetText($query); $clipOk = $true } catch {}
    if (-not $clipOk) { try { Set-Clipboard -Value $query; $clipOk = $true } catch {} }
    Start-Sleep -Milliseconds 140
    [MediaUI]::CtrlVk(0x41)
    Start-Sleep -Milliseconds 90
    [MediaUI]::PressVk(0x08)
    Start-Sleep -Milliseconds 90
    [MediaUI]::CtrlVk(0x56)
    Start-Sleep -Milliseconds 280
    [MediaUI]::PressVk(0x0D)
    Start-Sleep -Milliseconds 260
    Out-Json @{ ok = $true; action = "type"; method = "clipboard+keys"; query = $query; clipboard = $clipOk; window = $script:WinInfo }
    exit 0
}

if ($action -eq "key") {
    $vkMap = @{ "{ENTER}" = 0x0D; "{DOWN}" = 0x28; "{UP}" = 0x26; "{TAB}" = 0x09; "{ESC}" = 0x1B; "{BACKSPACE}" = 0x08; "{SPACE}" = 0x20 }
    if ($pressKey -and $vkMap.ContainsKey($pressKey.ToUpper())) { [MediaUI]::PressVk([byte]$vkMap[$pressKey.ToUpper()]) }
    elseif ($pressKey) { try { [System.Windows.Forms.SendKeys]::SendWait($pressKey) } catch {} }
    Out-Json @{ ok = $true; action = "key"; key = $pressKey; window = $script:WinInfo }
    exit 0
}

if (-not (Focus-Window)) {
    Out-Json @{ ok = $false; error = "focus_failed" }
    exit 0
}

if ($action -eq "focus") {
    Out-Json @{ ok = $true; action = "focus"; window = $script:WinInfo; title = $script:WinInfo.title }
    exit 0
}

if ($action -eq "click") {
    [MediaUI]::ClickAtMulti($clickX, $clickY, $clickCount)
    Out-Json @{ ok = $true; action = "click"; x = $clickX; y = $clickY; clicks = $clickCount; window = $script:WinInfo }
    exit 0
}

if (-not (Get-TargetWindow)) {
    Out-Json @{ ok = $false; error = "window_not_found"; running = $false }
    exit 0
}

if ($action -eq "dump") {
    $all = Get-All (Get-TargetWindow)
    $rows = @()
    $n = 0
    foreach ($el in $all) {
        $i = Elem-Info $el; if (-not $i) { continue }
        if ($i.name.Length -eq 0 -and $i.type -notlike "*Edit*") { continue }
        if ($i.off) { continue }
        $rows += @{ name = $i.name; type = $i.type; aid = $i.aid; x = [int]$i.x; y = [int]$i.y; w = [int]$i.w; h = [int]$i.h }
        $n++; if ($n -ge 180) { break }
    }
    Out-Json @{ ok = $true; window = $script:WinInfo; elements = $rows }
    exit 0
}

if ($action -eq "search" -or $action -eq "search_play" -or $action -eq "play") {
    $method = ""
    if ($action -eq "search" -or $action -eq "search_play") {
        $e = Find-BestEdit
        if ($e -and $e.el) {
            $method = Set-SearchText $e $query
        }
        if (-not $method -or $method -eq "") {
            # 先尝试点一下“搜索”按钮/入口，再找输入框；再退到 Ctrl+F
            $w = Get-TargetWindow; $all = Get-All $w
            foreach ($el in $all) {
                $i = Elem-Info $el; if (-not $i -or $i.off) { continue }
                $nm = ($i.name -replace "\s+", "")
                if ($nm -match "^(搜索|搜|搜索框|点此搜索)$" -and ($i.type -like "*Button*" -or $i.type -like "*Hyperlink*" -or $i.type -like "*Text*")) {
                    [void](Click-Elem $el); Start-Sleep -Milliseconds 450; break
                }
            }
            $e2 = Find-BestEdit
            if ($e2 -and $e2.el) {
                $method = Set-SearchText $e2 $query
            } else {
                [System.Windows.Forms.SendKeys]::SendWait("^f")
                Start-Sleep -Milliseconds 350
                $e3 = Find-BestEdit
                if ($e3 -and $e3.el) { $method = Set-SearchText $e3 $query }
                else {
                    [System.Windows.Forms.SendKeys]::SendWait((Escape-SendKeys $query))
                    Start-Sleep -Milliseconds 160
                    [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
                    $method = "hotkey+enter"
                }
            }
        }
        Start-Sleep -Milliseconds $qdelay
    }
    $results = @()
    $picked = @{ name = ""; type = ""; method = "" }
    if ($action -eq "search_play" -or $action -eq "play") {
        $results = @(Collect-Results $query)
        if ($results.Count -eq 0) {
            # UIA 取不到结果列表时退回键盘：结果页里先 Tab 再按序号下移回车
            [void](Focus-Window)
            [System.Windows.Forms.SendKeys]::SendWait("{TAB}")
            Start-Sleep -Milliseconds 250
            $idx = [Math]::Max(0, $index)
            for ($k = 0; $k -le $idx; $k++) {
                [System.Windows.Forms.SendKeys]::SendWait("{DOWN}")
                Start-Sleep -Milliseconds 120
            }
            [System.Windows.Forms.SendKeys]::SendWait("{ENTER}")
            $picked = @{ name = ("keyboard_result_" + $index); type = "keyboard"; method = "keyboard" }
            Start-Sleep -Milliseconds 2500
        } else {
            $idx = [Math]::Max(0, [Math]::Min($index, $results.Count - 1))
            $target = $results[$idx]
            $cm = Click-Elem $target.el
            $picked = @{ name = $target.name; type = $target.type; method = $cm }
            Start-Sleep -Milliseconds 2400
            # 视频点结果卡通常进详情页，再找“播放/立即播放”按钮
            $pb = Find-PlayButton
            if ($pb) {
                $pm = Click-Elem $pb
                $pi = Elem-Info $pb
                $picked.play_button = $pi.name
                $picked.play_method = $pm
                Start-Sleep -Milliseconds 2400
            }
        }
    }
    $sig = Playback-Signals
    $resNames = @()
    $k = 0
    foreach ($r in $results) { $resNames += $r.name; $k++; if ($k -ge 8) { break } }
    Out-Json @{
        ok = ($method -ne "" -or $action -eq "play"); action = $action; window = $script:WinInfo;
        method = $method; query = $query; result_count = $results.Count; results = $resNames;
        picked = $picked; signals = $sig; title = $script:WinInfo.title
    }
    exit 0
}

if ($action -eq "play_from_context") {
    # 仅对当前已打开页面点播放/选第 index 条
    $results = @(Collect-Results $query)
    $picked = @{ name = ""; type = ""; method = "" }
    if ($results.Count -gt 0) {
        $idx = [Math]::Max(0, [Math]::Min($index, $results.Count - 1))
        $target = $results[$idx]
        $cm = Click-Elem $target.el
        $picked = @{ name = $target.name; type = $target.type; method = $cm }
        Start-Sleep -Milliseconds 2400
    }
    $pb = Find-PlayButton
    if ($pb) {
        $pm = Click-Elem $pb; $pi = Elem-Info $pb
        $picked.play_button = $pi.name; $picked.play_method = $pm
        Start-Sleep -Milliseconds 2400
    }
    $sig = Playback-Signals
    $resNames = @(); $k = 0
    foreach ($r in $results) { $resNames += $r.name; $k++; if ($k -ge 8) { break } }
    Out-Json @{ ok = $true; action = $action; result_count = $results.Count; results = $resNames; picked = $picked; signals = $sig; title = $script:WinInfo.title; window = $script:WinInfo }
    exit 0
}

if ($action -eq "signals") {
    Out-Json @{ ok = $true; signals = (Playback-Signals); window = $script:WinInfo; title = $script:WinInfo.title }
    exit 0
}

Out-Json @{ ok = $false; error = "unknown_action" }
'''


def available() -> bool:
    return sys.platform == "win32"


def _run(action: str, proc_names: list[str], query: str = "", index: int = 0, wait_ms: int = 2200, timeout: float = 150.0, x: int = 0, y: int = 0, clicks: int = 1, key: str = "") -> dict:
    if not available():
        return {"ok": False, "error": "windows_only"}
    env = dict(os.environ)
    env["MEDIA_UI_ACTION"] = action
    env["MEDIA_UI_PROC_NAMES"] = ",".join(proc_names or [])
    env["MEDIA_UI_QUERY_B64"] = base64.b64encode((query or "").encode("utf-8")).decode("ascii") if query else ""
    env["MEDIA_UI_INDEX"] = str(int(index or 0))
    env["MEDIA_UI_WAIT_MS"] = str(int(wait_ms or 2200))
    env["MEDIA_UI_X"] = str(int(x or 0))
    env["MEDIA_UI_Y"] = str(int(y or 0))
    env["MEDIA_UI_CLICKS"] = str(int(clicks or 1))
    env["MEDIA_UI_KEY"] = key or ""
    env["PYTHONUTF8"] = "1"
    exe = "powershell.exe"
    # Windows PowerShell 5.1 用 -Command - 从 stdin 读脚本时会按 ANSI/GBK 解码，脚本里的中文
    # 字符串会变乱码导致整段解析失败、没有任何输出。改为写带 BOM 的 UTF-8 .ps1 文件再 -File 执行。
    import tempfile
    ps_path = ""
    try:
        with tempfile.NamedTemporaryFile("wb", suffix=".ps1", delete=False) as tf:
            tf.write(b"\xef\xbb\xbf" + _PS.encode("utf-8"))
            ps_path = tf.name
        proc = subprocess.run(
            [exe, "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", ps_path],
            env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        for line in reversed(out.splitlines()):
            if line.startswith("<<<JSON>>>"):
                return json.loads(line[len("<<<JSON>>>"):])
        return {"ok": False, "error": "no_output", "detail": out[-400:]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "uia_timeout"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"uia_failed:{type(exc).__name__}:{exc}"}
    finally:
        if ps_path:
            try:
                os.remove(ps_path)
            except OSError:
                pass


def windows(proc_names: list[str]) -> dict:
    return _run("windows", proc_names, timeout=20)


def running(proc_names: list[str]) -> bool:
    r = windows(proc_names)
    return bool(r.get("ok") and r.get("running"))


def search_and_play(proc_names: list[str], query: str, auto_play: bool = False, index: int = 0, wait_ms: int = 2200) -> dict:
    return _run("search_play" if auto_play else "search", proc_names, query=query, index=index, wait_ms=wait_ms, timeout=160)


def play_from_context(proc_names: list[str], query: str, index: int = 0) -> dict:
    return _run("play_from_context", proc_names, query=query, index=index, timeout=80)


def focus(proc_names: list[str]) -> dict:
    """只做 Win32 级别的激活并返回窗口矩形（不碰 UIA，DirectUI/启动中窗口也不会卡住）。"""
    return _run("focus", proc_names, timeout=20)


def signals(proc_names: list[str]) -> dict:
    return _run("signals", proc_names, timeout=25)


def dump(proc_names: list[str]) -> dict:
    return _run("dump", proc_names, timeout=30)


def click_at(proc_names: list[str], x: int, y: int, clicks: int = 1) -> dict:
    """按 OCR/视觉定位后的屏幕坐标点击（不盲点固定坐标）。"""
    return _run("click", proc_names, x=int(x), y=int(y), clicks=int(clicks), timeout=25)


def type_text(proc_names: list[str], text: str) -> dict:
    """把关键词粘贴到当前焦点输入框并回车（走剪贴板，支持中文）。"""
    return _run("type", proc_names, query=text, timeout=30)


def press_key(proc_names: list[str], key: str) -> dict:
    return _run("key", proc_names, key=key, timeout=20)