<#
.SYNOPSIS
    跑团回放转写：抽轨、转写、入库、网页按虚拟时钟回放。

.EXAMPLE
    pwsh -NoProfile -File .\run.ps1 -Video "E:\带团\COC\七伏市奇谭\跑团记录\Tinda-第三车\录屏.mp4" -Start 600 -Duration 600 -Speed 8

.EXAMPLE
    pwsh -NoProfile -File .\run.ps1 -Video "..." -Force
#>
param(
    [Parameter(Mandatory = $true)]
    [string]$Video,

    [double]$Start = -1,
    [double]$Duration = -1,
    [double]$Speed = 4,
    [int]$Port = 8765,
    [string]$Rulebook = 'coc7',
    [string]$Module = '',
    [int]$Speakers = 0,
    [switch]$Force,
    [switch]$TranscribeOnly
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw "虚拟环境不存在：$py"
}
if (-not (Test-Path -LiteralPath $Video)) {
    throw "视频不存在：$Video"
}

$cliArgs = @($Video, '--speed', $Speed, '--port', $Port, '--rulebook', $Rulebook)
if ($Module) { $cliArgs += @('--module', $Module) }
if ($Speakers -gt 0) { $cliArgs += @('--speakers', $Speakers) }
if ($Start -ge 0) { $cliArgs += @('--start', $Start) }
if ($Duration -gt 0) { $cliArgs += @('--duration', $Duration) }
if ($Force) { $cliArgs += '--force' }
if ($TranscribeOnly) { $cliArgs += '--transcribe-only' }

Write-Host "启动回放：倍速 $Speed，端口 $Port" -ForegroundColor Cyan
& $py run_replay.py @cliArgs
