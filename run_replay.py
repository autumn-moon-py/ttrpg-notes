"""阶段 1 入口：视频 -> 抽轨 -> 转写 -> 入库 -> 网页按虚拟时钟回放。

用法示例：
    .venv\\Scripts\\python.exe run_replay.py "E:\\...\\录屏.mp4" --start 600 --duration 600 --speed 8
"""

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

from app import asr, config, replay, store, vocab


def main():
    ap = argparse.ArgumentParser(description="跑团录像回放转写验证")
    ap.add_argument("video", help="视频文件路径")
    ap.add_argument("--start", type=float, default=None, help="起始秒，用于截取片段")
    ap.add_argument("--duration", type=float, default=None, help="截取时长（秒）")
    ap.add_argument("--speed", type=float, default=4.0, help="回放倍速")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--rulebook", default="coc7", help="规则包名，如 coc7")
    ap.add_argument("--module", default="", help="模组包名，如 module_tinda")
    ap.add_argument("--speakers", type=int, default=0, help="已知人数时指定（如 5），0 为自动估计")
    ap.add_argument("--profile", default="", help="声纹档案名（默认取录像所在文件夹名）")
    ap.add_argument("--force", action="store_true", help="强制重新转写")
    ap.add_argument("--transcribe-only", action="store_true", help="只转写，不启动服务")
    args = ap.parse_args()

    video = Path(args.video)
    if not video.exists():
        sys.exit(f"找不到视频：{video}")

    store.init_db()
    # clip_key 带上模型与预处理版本，方便新旧结果并存对比
    tag = f"{config.asr_model_name()}_p1"
    clip_key = f"{video.stem}_{int(args.start or 0)}_{int(args.duration or 0)}_{tag}"
    session_id = store.get_or_create_session(
        video.stem, str(video), clip_key, args.rulebook, args.module
    )
    vocab.set_context(session_id, args.rulebook, args.module)

    existing = store.count_utterances(session_id)
    if args.force or existing == 0:
        print(f"[1/3] 抽取音频：{clip_key}")
        wav = replay.extract_wav(video, clip_key, args.start, args.duration)
        print(f"[2/3] 转写中（{config.asr_runtime()}）")
        profile_key = args.profile or video.parent.name
        items = list(asr.transcribe(wav, speakers=args.speakers, profile_key=profile_key))
        store.replace_utterances(session_id, items)
        speakers = sorted({i["speaker"] for i in items if i.get("speaker") is not None})
        names = {i["speaker"]: i.get("speaker_name") for i in items
                 if i.get("speaker") is not None and i.get("speaker_name")}
        print(f"      完成，共 {len(items)} 句，识别出 {len(speakers)} 个说话人（{speakers}）")
        if names:
            print(f"      已匹配声纹档案：{names}")
        print("      启动后可在网页左侧「说话人」或转写旁点击标记姓名")
    else:
        print(f"[1/3] 已有转写，跳过（{existing} 句，--force 可重跑）")

    if args.transcribe_only:
        print("已完成转写，未启动服务")
        return

    import uvicorn

    from app.server import create_app

    url = f"http://127.0.0.1:{args.port}"
    print(f"[3/3] 打开 {url}  倍速 {args.speed}")
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(create_app(session_id, args.speed), host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
