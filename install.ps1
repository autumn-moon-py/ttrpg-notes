<#
.SYNOPSIS
    初始化运行环境：虚拟环境、依赖，可选 GPU 运行库与说话人分离依赖。

.EXAMPLE
    pwsh -NoProfile -File .\install.ps1

.EXAMPLE
    pwsh -NoProfile -File .\install.ps1 -Cuda -Diar
#>
param(
    [switch]$Cuda,
    [switch]$Diar,
    [string]$IndexUrl = 'https://pypi.tuna.tsinghua.edu.cn/simple'
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    Write-Host '创建虚拟环境 .venv' -ForegroundColor Cyan
    python -m venv .venv
}

& $py -m pip install -U pip -i $IndexUrl
& $py -m pip install -r requirements.txt -i $IndexUrl

if ($Cuda) {
    Write-Host '安装 CUDA 运行库' -ForegroundColor Cyan
    & $py -m pip install nvidia-cublas-cu12 nvidia-cudnn-cu12 -i $IndexUrl
}

if ($Diar) {
    Write-Host '检查说话人声纹依赖' -ForegroundColor Cyan
    & $py -m pip install sherpa-onnx parselmouth -i $IndexUrl
}

Write-Host ''
Write-Host '依赖安装完成。接下来：' -ForegroundColor Green
Write-Host '  1. 在 data/llm.env 填 LLM_API_KEY'
Write-Host '  2. 从 ModelScope 下载 Qwen3-ASR 与 ForcedAligner 模型（见 README）'
Write-Host '  3. 运行 .\download-diar.ps1 下载 CAM++ 声纹模型'
Write-Host '  4. 运行 .\doctor.ps1 自检'
