<#
.SYNOPSIS
    下载 sherpa-onnx 的 CAM++ 声纹模型（在线说话人聚类使用）。
#>
param(
    [string]$Dest = 'D:\project\web\ttrpg-notes\data\models\diar'
)

$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force -Path $Dest | Out-Null

$embUrl = 'https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx'
$embPath = Join-Path $Dest '3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx'
if (-not (Test-Path -LiteralPath $embPath)) {
    Write-Host '==> CAM++ speaker embedding model'
    curl.exe -L --retry 3 --retry-delay 2 --max-time 900 -o $embPath $embUrl
}

Get-ChildItem -LiteralPath $Dest -Recurse -File |
    Select-Object FullName, @{ n = 'MB'; e = { [math]::Round($_.Length / 1MB, 2) } } |
    Format-Table -AutoSize
