<#
.SYNOPSIS
    停止占用指定端口的回放服务。

.EXAMPLE
    pwsh -NoProfile -File .\stop.ps1
#>
param(
    [int]$Port = 8765
)

$ErrorActionPreference = 'Stop'

$conn = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if (-not $conn) {
    Write-Host "端口 $Port 无监听" -ForegroundColor Yellow
    return
}

$conn.OwningProcess | Select-Object -Unique | ForEach-Object {
    Stop-Process -Id $_ -Force
    Write-Host "已停止进程 $_（端口 $Port）" -ForegroundColor Green
}
