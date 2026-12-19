<#
.SYNOPSIS
    环境自检：依赖、GPU、模型、密钥、端口。
#>
param([int]$Port = 8765)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

$py = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py)) {
    throw "虚拟环境不存在，请先运行 .\install.ps1"
}

$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

@'
from pathlib import Path

from app import config, diarize, llm

ok = lambda flag: "OK" if flag else "缺失"
print("Python", __import__("sys").version.split()[0])

try:
    import torch
    print("torch", torch.__version__, "CUDA 设备数", torch.cuda.device_count())
except Exception as exc:
    print("torch 缺失", exc)

try:
    import qwen_asr  # noqa
    print("qwen-asr", "OK")
except Exception as exc:
    print("qwen-asr", "缺失", exc)

try:
    import sherpa_onnx  # noqa
    print("sherpa-onnx", "OK")
except Exception as exc:
    print("sherpa-onnx", "缺失（说话人声纹需要）", exc)

try:
    import soundcard  # noqa
    print("soundcard", "OK")
except Exception as exc:
    print("soundcard", "缺失（实时采集需要）", exc)

print("转写模型", config.QWEN3_ASR_DIR, ok(config.QWEN3_ASR_DIR.exists()))
print("对齐模型", config.QWEN3_ALIGNER_DIR, ok(config.QWEN3_ALIGNER_DIR.exists()))
print("声纹模型", diarize.EMB_MODEL, ok(diarize.available()))
print("模型目录", config.MODELS, ok(config.MODELS.exists()))
print("LLM", llm.describe(), ok(llm.available()))
print("实时静音补写阈值", f"{config.LIVE_IDLE_FLUSH:.0f}s")
'@ | & $py -

$busy = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($busy) {
    Write-Host "端口 $Port 已被占用（PID $($busy.OwningProcess -join ','))"
} else {
    Write-Host "端口 $Port 可用"
}
