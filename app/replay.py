"""音频抽取。把视频轨转成 16k 单声道 wav，并做轻量预处理。"""

import subprocess
from pathlib import Path

from . import config

# 高通去低频轰鸣，响度归一把音量拉齐，避免忽大忽小影响识别
AUDIO_FILTER = "highpass=f=80,loudnorm=I=-16:TP=-1.5:LRA=11"


def extract_wav(video: Path, clip_key: str, start: float | None = None, duration: float | None = None) -> Path:
    out = config.CHUNKS / f"{clip_key}.wav"
    if out.exists() and out.stat().st_size > 0:
        return out
    cmd = ["ffmpeg", "-y", "-v", "error"]
    if start is not None:
        cmd += ["-ss", str(start)]
    if duration is not None:
        cmd += ["-t", str(duration)]
    cmd += [
        "-i", str(video),
        "-vn", "-ac", "1", "-ar", "16000",
        "-af", AUDIO_FILTER,
        "-f", "wav", str(out),
    ]
    subprocess.run(cmd, check=True)
    return out


def probe_duration(path: Path) -> float:
    cmd = [
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ]
    out = subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()
    return float(out)
