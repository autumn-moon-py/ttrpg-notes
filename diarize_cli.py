"""对指定会话的音频跑在线声纹聚类，并把说话人挂到每句转写上。"""

import argparse
from collections import defaultdict

from app import config, diarize, store


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", type=int, required=True)
    ap.add_argument("--threshold", type=float, default=config.SPEAKER_THRESHOLD)
    ap.add_argument("--speakers", type=int, default=0, help="已知人数时指定（如 5），0 为自动估计")
    ap.add_argument("--profile", default="", help="声纹档案名，用于自动匹配已命名说话人")
    args = ap.parse_args()

    store.init_db()
    if not diarize.available():
        raise SystemExit("声纹模型缺失，请先运行 download-diar.ps1")

    with store.connect() as conn:
        row = conn.execute(
            "SELECT clip_key FROM session WHERE id = ?", (args.session,)
        ).fetchone()
    if not row:
        raise SystemExit(f"会话 {args.session} 不存在")

    wav = config.CHUNKS / f"{row['clip_key']}.wav"
    if not wav.exists():
        raise SystemExit(f"找不到音频：{wav}")

    print(f"音频：{wav.name}，声纹聚类（阈值 {args.threshold}，人数 {args.speakers or '自动'}）")
    tracker = diarize.analyze_wav(wav, threshold=args.threshold,
                                  target_speakers=args.speakers,
                                  profile_key=args.profile)
    labels = sorted({int(t["speaker"]) for t in tracker.turns()})
    print(f"识别出 {len(labels)} 个说话人：{labels}")

    durations = defaultdict(float)
    for turn in tracker.turns():
        durations[turn["speaker"]] += turn["end"] - turn["start"]
    for label in labels:
        g = tracker.gender_of(label) or "未知"
        name = tracker.name_of(label)
        who = f"{name}，" if name else ""
        print(f"  说话人 {label}（{who}{g}）：{durations[label]:.0f} 秒")

    changed = diarize.assign_to_utterances(args.session, tracker)
    print(f"已为 {changed} 句转写挂上说话人，可在网页上点击说话人标记姓名")


if __name__ == "__main__":
    main()
