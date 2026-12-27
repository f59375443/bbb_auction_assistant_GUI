$ErrorActionPreference = 'Stop'
$Root = $PSScriptRoot
$rt = Join-Path $Root 'runtime'
$ipc = Join-Path $rt 'ipc'
$ready = Join-Path $ipc 'ready.txt'
$helper = Join-Path $rt 'admin_helper.ps1'
if (Test-Path -LiteralPath $ready) {
    $old = (Get-Content -LiteralPath $ready -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($old -and (Get-Process -Id $old -ErrorAction SilentlyContinue)) {
        Write-Host "管理员桥已经在运行，PID=$old"
        exit 0
    }
}
$args = @('-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File',('"' + $helper + '"'),'-IpcDir',('"' + $ipc + '"'))
$p = Start-Process -FilePath 'powershell.exe' -Verb RunAs -ArgumentList $args -PassThru
for ($i=0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 250
    if ((Test-Path -LiteralPath $ready) -and (Get-Process -Id (Get-Content -LiteralPath $ready -ErrorAction SilentlyContinue) -ErrorAction SilentlyContinue)) {
        Write-Host "管理员桥已连接，PID=$((Get-Content -LiteralPath $ready -Raw).Trim())"
        exit 0
    }
}
Write-Host '管理员桥没有在预期时间内启动；请检查是否拒绝了管理员权限提示。'
exit 1
