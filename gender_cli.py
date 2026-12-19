"""用基频估计每个说话人的性别，辅助判断谁是谁。

男性基频通常 85-160 Hz，女性 180-260 Hz。取每个说话人若干较长片段的
F0 中位数，比单段更稳。
"""

import argparse
import statistics
import wave

import numpy as np
import parselmouth

from app import config, store

SR = 16000


def read_segment(wav_path, start: float, end: float):
    with wave.open(str(wav_path), "rb") as f:
        total = f.getnframes()
        a = max(0, int(start * SR))
        b = min(total, int(end * SR))
        if b - a < SR * 0.5:
            return None
        f.setpos(a)
        raw = f.readframes(b - a)
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def median_f0(x):
    snd = parselmouth.Sound(x, sampling_frequency=SR)
    pitch = snd.to_pitch(time_step=0.01, pitch_floor=60, pitch_ceiling=400)
    vals = pitch.selected_array["frequency"]
    vals = vals[vals > 0]
    if len(vals) < 10:
        return None
    return float(np.median(vals))


def classify(f0):
    if f0 is None:
        return "未知"
    if f0 < 155:
        return "男"
    if f0 > 175:
        return "女"
    return "不确定"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", type=int, required=True)
    ap.add_argument("--samples", type=int, default=14, help="每个说话人取样片段数")
    args = ap.parse_args()

    store.init_db()
    with store.connect() as conn:
        row = conn.execute(
            "SELECT clip_key FROM session WHERE id = ?", (args.session,)
        ).fetchone()
    if not row:
        raise SystemExit(f"会话 {args.session} 不存在")

    wav = config.CHUNKS / f"{row['clip_key']}.wav"
    if not wav.exists():
        raise SystemExit(f"找不到音频：{wav}")

    rows = store.list_utterances(args.session)
    by_speaker = {}
    for u in rows:
        if u["speaker_id"] is None:
            continue
        by_speaker.setdefault(u["speaker_id"], []).append(u)

    print(f"音频：{wav.name}\n")
    for speaker, items in sorted(by_speaker.items()):
        # 长句容易跨多个说话人，优先取 1.5-4 秒的短句，基频更纯
        short = [
            u for u in items if 1.5 <= (u["t_end"] - u["t_start"]) <= 4.0
        ]
        pool = short if len(short) >= 4 else items
        pool.sort(key=lambda u: u["t_end"] - u["t_start"], reverse=True)
        values = []
        for u in pool[: args.samples]:
            seg = read_segment(wav, u["t_start"], u["t_end"])
            if seg is None:
                continue
            f0 = median_f0(seg)
            if f0:
                values.append(f0)
        f0_med = statistics.median(values) if values else None
        shown = f"{f0_med:.0f} Hz" if f0_med else "无法估计"
        spread = ""
        if len(values) >= 4:
            vals = sorted(values)
            p10 = vals[max(0, int(len(vals) * 0.1))]
            p90 = vals[min(len(vals) - 1, int(len(vals) * 0.9))]
            gap = p90 - p10
            spread = f"  P10-P90 {p10:.0f}-{p90:.0f}"
            if gap > 55:
                spread += "  可能混合"
        guess = classify(f0_med)
        store.set_speaker_gender(args.session, speaker, guess)
        print(f"说话人 {speaker}: {shown:>9}  {guess}  样本 {len(values)} 段{spread}")


if __name__ == "__main__":
    main()
