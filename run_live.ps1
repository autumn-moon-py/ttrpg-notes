<#
.SYNOPSIS
    实时模式：麦克风 + 系统声 -> 逐句转写 -> 网页实时出笔记。

.EXAMPLE
    pwsh -NoProfile -File .\run_live.ps1 -Module module_tinda

.EXAMPLE
    pwsh -NoProfile -File .\run_live.ps1 -Wav .\data\chunks\test.wav -Speed 8
#>
param(
    [string]$Rulebook = 'coc7',
    [string]$Module = '',
    [int]$Port = 8765,
    [string]$Wav = '',
    [double]$Speed = 1.0,
    [string]$Title = '实时跑团',
    [string]$Profile = '',
    [ValidateSet('mic', 'cueboard')]
    [string]$Input = 'mic',
    [string]$CueboardAddr = '127.0.0.1:8767'
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw "虚拟环境不存在：$py"
}

$cliArgs = @('live.py', '--port', "$Port", '--rulebook', $Rulebook, '--title', $Title)
if ($Module) { $cliArgs += @('--module', $Module) }
if ($Profile) { $cliArgs += @('--profile', $Profile) }
if ($Wav) { $cliArgs += @('--wav', $Wav, '--speed', "$Speed") }
$cliArgs += @('--input', $Input)
if ($Input -eq 'cueboard') { $cliArgs += @('--cueboard-addr', $CueboardAddr) }

& $py @cliArgs
