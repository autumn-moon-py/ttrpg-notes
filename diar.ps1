<#
.SYNOPSIS
    对会话重跑在线声纹聚类并挂上说话人。

.EXAMPLE
    pwsh -NoProfile -File .\diar.ps1 -Session 3
#>
param(
    [Parameter(Mandatory = $true)]
    [int]$Session,

    [double]$Threshold = 0.25,

    [int]$Speakers = 0
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw "虚拟环境不存在：$py"
}

$cliArgs = @('diarize_cli.py', '--session', $Session, '--threshold', $Threshold)
if ($Speakers -gt 0) { $cliArgs += @('--speakers', $Speakers) }

& $py @cliArgs
