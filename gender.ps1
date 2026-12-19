<#
.SYNOPSIS
    估计每个说话人的性别。

.EXAMPLE
    pwsh -NoProfile -File .\gender.ps1 -Session 3
#>
param(
    [Parameter(Mandatory = $true)]
    [int]$Session
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw "虚拟环境不存在：$py"
}

& $py gender_cli.py --session $Session
