param([Parameter(Mandatory=$true)][string]$IpcDir)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type @'
using System;
using System.Runtime.InteropServices;
using System.Threading;
public static class AW {
 [StructLayout(LayoutKind.Sequential)] public struct RECT { public int Left,Top,Right,Bottom; }
 [StructLayout(LayoutKind.Sequential)] public struct POINT { public int X,Y; }
 [StructLayout(LayoutKind.Sequential)] struct MI { public int dx,dy; public uint mouseData,dwFlags,time; public IntPtr extra; }
 [StructLayout(LayoutKind.Sequential)] struct KI { public ushort wVk,wScan; public uint dwFlags,time; public IntPtr extra; }
 [StructLayout(LayoutKind.Sequential)] struct HI { public uint uMsg; public ushort l,h; }
 [StructLayout(LayoutKind.Explicit)] struct INP { [FieldOffset(0)] public uint type; [FieldOffset(8)] public MI mi; [FieldOffset(8)] public KI ki; [FieldOffset(8)] public HI hi; }
 [DllImport("user32.dll",SetLastError=true)] static extern uint SendInput(uint n,INP[] p,int cb);
 [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();
 [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr h,out RECT r);
 [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
 [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr h);
 [DllImport("user32.dll")] static extern void keybd_event(byte vk,byte scan,uint flags,UIntPtr extra);
 [DllImport("user32.dll")] static extern void SwitchToThisWindow(IntPtr h,bool altTab);
 [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr h,int n);
 [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr h);
 [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr h);
 [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr h,out uint pid);
 [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint a,uint b,bool f);
 [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
 [DllImport("user32.dll")] public static extern bool SetCursorPos(int x,int y);
 [DllImport("user32.dll")] public static extern bool GetCursorPos(out POINT p);
 [DllImport("user32.dll")] public static extern bool PrintWindow(IntPtr h,IntPtr dc,uint flags);
 [DllImport("user32.dll")] public static extern uint MapVirtualKey(uint c,uint t);
 static uint Send(INP[] a){ uint r=SendInput((uint)a.Length,a,Marshal.SizeOf(typeof(INP))); if(r==0) throw new Exception("SendInput err "+Marshal.GetLastWin32Error()); return r; }
 public static bool Foreground(IntPtr h){
   if(IsIconic(h)){ShowWindow(h,9);Thread.Sleep(180);} if(GetForegroundWindow()==h) return true;
   uint pid; uint fg=GetWindowThreadProcessId(GetForegroundWindow(),out pid); uint target=GetWindowThreadProcessId(h,out pid); uint me=GetCurrentThreadId();
   bool attachedFg=AttachThreadInput(me,fg,true); bool attachedTarget=AttachThreadInput(me,target,true);
   try{
    for(int i=0;i<5;i++){
     // A harmless Alt tap makes this input thread eligible to change foreground under the foreground lock.
     keybd_event(0x12,0,0,UIntPtr.Zero); keybd_event(0x12,0,2,UIntPtr.Zero);
     ShowWindow(h,5); BringWindowToTop(h); SetForegroundWindow(h); Thread.Sleep(180);
     if(GetForegroundWindow()==h) return true;
    }
    SwitchToThisWindow(h,true); Thread.Sleep(300);
    if(GetForegroundWindow()==h) return true;
    BringWindowToTop(h); SetForegroundWindow(h); Thread.Sleep(180);
    return GetForegroundWindow()==h;
   } finally {
    if(attachedTarget) AttachThreadInput(me,target,false);
    if(attachedFg) AttachThreadInput(me,fg,false);
   }
  }
 public static void Mouse(bool down,bool right,bool middle){
  uint f=right?(down?0x8u:0x10u):(middle?(down?0x20u:0x40u):(down?0x2u:0x4u)); INP[] a=new INP[1]; a[0].type=0; a[0].mi.dwFlags=f; Send(a);
 }
 public static void Wheel(int d){ INP[] a=new INP[1]; a[0].type=0; a[0].mi.dwFlags=0x800; a[0].mi.mouseData=unchecked((uint)d); Send(a); }
 public static void Key(ushort vk,uint flags){ INP[] a=new INP[1]; a[0].type=1; a[0].ki.wVk=vk; a[0].ki.wScan=(ushort)MapVirtualKey(vk,0); a[0].ki.dwFlags=flags; Send(a); }
}
'@
New-Item -ItemType Directory -Path $IpcDir -Force | Out-Null
$Req=Join-Path $IpcDir 'req'; $Rsp=Join-Path $IpcDir 'rsp'
New-Item -ItemType Directory -Path $Req -Force | Out-Null
New-Item -ItemType Directory -Path $Rsp -Force | Out-Null
[AW]::SetProcessDPIAware() | Out-Null
$log=Join-Path $IpcDir 'helper.log'
# Hold the marker open for the entire lifetime. Only one writer per IPC directory.
$ready=Join-Path $IpcDir 'ready.txt'
try {
 $lease=[IO.File]::Open($ready,'Create','Write','Read')
} catch [IO.IOException] {
 if (($_.Exception.GetBaseException().HResult -band 65535) -eq 32) { return }
 throw
}
try {
$pidBytes=[Text.Encoding]::ASCII.GetBytes([string]$PID)
$lease.Write($pidBytes,0,$pidBytes.Length)
$lease.Flush()
Add-Content -LiteralPath $log -Value ("[{0}] helper started pid={1} user={2}" -f (Get-Date).ToString('HH:mm:ss'),$PID,$env:USERNAME) -Encoding UTF8
$stop=Join-Path $IpcDir 'stop.flag'
$appRoot=Split-Path -Parent $PSScriptRoot
$appStop=Join-Path $appRoot 'STOP'
$capturesRoot=[IO.Path]::GetFullPath((Join-Path (Split-Path -Parent $IpcDir) 'captures'))
while(-not (Test-Path -LiteralPath $stop)){
 $files=@(Get-ChildItem -LiteralPath $Req -Filter 'req_*.json' -File -ErrorAction SilentlyContinue | Sort-Object Name)
 if($files.Count -eq 0){Start-Sleep -Milliseconds 25;continue}
 foreach($f in $files){
  if(Test-Path -LiteralPath $stop){break}
  # Claim before executing. A failed reply must never replay an input.
  $claimed=$f.FullName+'.processing'
  try { [IO.File]::Move($f.FullName,$claimed) }
  catch [IO.FileNotFoundException] { continue }
  $out=Join-Path $Rsp ('rsp_'+$f.BaseName.Substring(4)+'.json')
  $res=[ordered]@{ok=$false;cmd='';error='';time=(Get-Date).ToString('HH:mm:ss')}
  try{
   $q=Get-Content -LiteralPath $claimed -Raw -Encoding UTF8 | ConvertFrom-Json
    $res.cmd=[string]$q.cmd
    $h=(Get-Process -Name BH3 -ErrorAction Stop | Select-Object -First 1).MainWindowHandle
    if($h -eq [IntPtr]::Zero){throw 'window handle zero'}
    $inputCmds=@('click','move','wheel','key','type')
    if($inputCmds -contains [string]$q.cmd){
      if(Test-Path -LiteralPath $appStop){throw 'STOP active: input refused'}
      if(-not [AW]::Foreground($h)){throw 'foreground game window not obtained: input refused'}
    }
    switch([string]$q.cmd){
    'focus' { $ok=[AW]::Foreground($h); $res.ok=[bool]$ok; $res.fg=[int64][AW]::GetForegroundWindow(); $res.target=[int64]$h; if(-not $ok){$res.error='foreground game window not obtained'} }
    'ping' { $r=New-Object AW+RECT; [AW]::GetWindowRect($h,[ref]$r)|Out-Null; $res.ok=$true; $res.rect=@($r.Left,$r.Top,$r.Right,$r.Bottom); $res.fg=[int64][AW]::GetForegroundWindow() }
    'shot' {
      $r=New-Object AW+RECT; [AW]::GetWindowRect($h,[ref]$r)|Out-Null; $w=$r.Right-$r.Left; $hh=$r.Bottom-$r.Top
      $shotPath=[IO.Path]::GetFullPath([string]$q.path)
      if(-not $shotPath.StartsWith($capturesRoot+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){throw 'shot path must stay inside local captures'}
      $dir=Split-Path -Parent $shotPath; if($dir -and -not (Test-Path -LiteralPath $dir)){New-Item -ItemType Directory -Path $dir -Force|Out-Null}
      $bmp=[System.Drawing.Bitmap]::new($w,$hh)
      try {
        $g=[System.Drawing.Graphics]::FromImage($bmp)
        try {
          $dc=$g.GetHdc()
          try { $ok=[AW]::PrintWindow($h,$dc,2) }
          finally { $g.ReleaseHdc($dc) }
        } finally { $g.Dispose() }
        if(-not $ok){ throw 'PrintWindow failed' }
        $stream=[IO.File]::Open($shotPath,'Create','Write','None')
        try { $bmp.Save($stream,[System.Drawing.Imaging.ImageFormat]::Png) }
        finally { $stream.Dispose() }
      } finally { $bmp.Dispose() }
      $res.ok=$true; $res.path=$shotPath; $res.w=$w; $res.h=$hh; $res.fg=[int64][AW]::GetForegroundWindow()
    }
    'click' {
      $fg=$true; $x=[int]$q.x; $y=[int]$q.y; [AW]::SetCursorPos($x-1,$y-1)|Out-Null; Start-Sleep -Milliseconds 45; [AW]::SetCursorPos($x,$y)|Out-Null; Start-Sleep -Milliseconds 80
     $right=([string]$q.button -eq 'right'); $cnt=[int]$q.count; if($cnt -lt 1){$cnt=1}
     for($i=0;$i -lt $cnt;$i++){[AW]::Mouse($true,$right,$false);Start-Sleep -Milliseconds 45;[AW]::Mouse($false,$right,$false);if($i -lt $cnt-1){Start-Sleep -Milliseconds 85}}
     $pt=New-Object AW+POINT; [AW]::GetCursorPos([ref]$pt)|Out-Null; $res.ok=$true; $res.fg=[bool]$fg; $res.cursor=@($pt.X,$pt.Y)
    }
    'move' { $fg=$true; [AW]::SetCursorPos([int]$q.x,[int]$q.y)|Out-Null; $res.ok=$true; $res.fg=[bool]$fg }
    'wheel' { $fg=$true; [AW]::SetCursorPos([int]$q.x,[int]$q.y)|Out-Null; Start-Sleep -Milliseconds 80; for($i=0;$i -lt [int]$q.count;$i++){[AW]::Wheel([int]$q.delta);Start-Sleep -Milliseconds 75}; $res.ok=$true; $res.fg=[bool]$fg }
    'key' {
      $fg=$true; $map=@{'enter'=13;'esc'=27;'space'=32;'backspace'=8;'delete'=46;'tab'=9;'ctrl'=17;'shift'=16;'alt'=18;'left'=37;'up'=38;'right'=39;'down'=40}
     $k=([string]$q.key).ToLower(); $vk=0
     if($map.ContainsKey($k)){$vk=$map[$k]} elseif($k.Length -eq 1 -and $k -match '[0-9]'){$vk=48+[int][char]$k} elseif($k.Length -eq 1 -and $k -match '[a-z]'){$vk=[int][char]::ToUpper($k[0])} else{throw "unknown key $k"}
     [AW]::Key([uint16]$vk,0); Start-Sleep -Milliseconds 40; [AW]::Key([uint16]$vk,2); $res.ok=$true; $res.fg=[bool]$fg
    }
    'type' {
      $fg=$true; $pun=@{'.'=190;','=188;'-'=189;' '=32}
     foreach($ch in ([string]$q.text).ToCharArray()){ $s=[string]$ch; $vk=0; if($s -match '[0-9]'){$vk=48+[int][char]$s} elseif($s -match '[a-zA-Z]'){$vk=[int][char]::ToUpper($s[0])} elseif($pun.ContainsKey($s)){$vk=$pun[$s]} else{throw "bad char $s"}; [AW]::Key([uint16]$vk,0); Start-Sleep -Milliseconds 30; [AW]::Key([uint16]$vk,2); Start-Sleep -Milliseconds 45 }
     $res.ok=$true; $res.fg=[bool]$fg
    }
    default { throw ('unknown cmd '+[string]$q.cmd) }
   }
  }catch{ $res.ok=$false; if(-not $res.error){$res.error=$_.Exception.Message} }
  try{
   $tmp=$out+'.tmp'
   [IO.File]::WriteAllText($tmp,($res|ConvertTo-Json -Depth 5 -Compress),[Text.UTF8Encoding]::new($false))
   [IO.File]::Move($tmp,$out)
  } catch {
   $res.ok=$false
   $res.error="Cannot publish reply: $($_.Exception.Message)"
  } finally {
   Remove-Item -LiteralPath $claimed -Force -ErrorAction SilentlyContinue
  }
  Add-Content -LiteralPath $log -Value ("[{0}] {1} ok={2} {3}" -f $res.time,$res.cmd,$res.ok,$res.error) -Encoding UTF8 -ErrorAction SilentlyContinue
 }
}
} finally {
 $lease.Dispose()
 Remove-Item -LiteralPath $ready -Force -ErrorAction SilentlyContinue
}
