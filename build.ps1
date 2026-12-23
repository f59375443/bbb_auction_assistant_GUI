param([string]$Output = 'dist', [string]$Python = 'python')
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $target = Join-Path $Output 'Windows可运行版'
    if (Test-Path -LiteralPath $target) { throw '请指定全新输出目录，禁止覆盖正在使用的安装。' }
    $env:PYTHONDONTWRITEBYTECODE = '1'
    & $Python -B -m PyInstaller --log-level WARN --workpath (Join-Path $Output 'work') --distpath $Output public.spec
    if ($LASTEXITCODE) { throw "构建失败，退出码 $LASTEXITCODE" }
    foreach ($name in 'runtime','runs') { New-Item -ItemType Directory -Path (Join-Path $target $name) | Out-Null }
    Copy-Item -LiteralPath config.example.json -Destination (Join-Path $target 'config.json')
    Copy-Item -LiteralPath dashboard.config.example.json -Destination (Join-Path $target 'dashboard.config.json')
    Set-Content -LiteralPath (Join-Path $target 'STOP') -Encoding utf8 -Value '首次运行默认暂停。请确认当前账号昵称、窗口布局和本机桥，核实后由本人使用菜单 5 解除。'
    & (Join-Path $target '竞拍自动助手.exe') --status
    if ($LASTEXITCODE) { throw '助手自检失败' }
    & (Join-Path $target '竞拍状态看板.exe') --print-status
    if ($LASTEXITCODE) { throw '看板自检失败' }
} finally { Pop-Location }
