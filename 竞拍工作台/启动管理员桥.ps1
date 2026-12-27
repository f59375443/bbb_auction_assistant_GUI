$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$rt = Join-Path $Root 'runtime'
$ipc = Join-Path $rt 'ipc'
$ready = Join-Path $ipc 'ready.txt'
$helper = Join-Path $rt 'admin_helper.ps1'
function Get-ActiveBridgeId {
    # An unlocked marker may have been copied with the installation.
    if (-not [IO.File]::Exists($ready)) { return }
    try {
        [IO.File]::OpenRead($ready).Dispose()
        return
    } catch [IO.IOException] {
        if (($_.Exception.GetBaseException().HResult -band 65535) -ne 32) { return }
    }
    $ownerId = Get-Content -LiteralPath $ready -First 1 -ErrorAction SilentlyContinue
    if ($ownerId -match '^\d+$' -and (Get-Process -Id $ownerId -ErrorAction SilentlyContinue)) { return $ownerId }
}
$ownerId = Get-ActiveBridgeId
if ($ownerId) {
    Write-Host "管理员桥已经在运行，PID=$ownerId"
    exit 0
}
$args = @('-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File',('"' + $helper + '"'),'-IpcDir',('"' + $ipc + '"'))
$p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -WindowStyle Hidden -ArgumentList $args -PassThru
for ($i=0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 250
    $ownerId = Get-ActiveBridgeId
    if ($ownerId) {
        Write-Host "管理员桥已连接，PID=$ownerId"
        exit 0
    }
}
Write-Host '管理员桥没有在预期时间内启动；请检查是否拒绝了管理员权限提示。'
exit 1
