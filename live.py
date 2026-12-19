"""实时模式入口：采集声音、逐句转写、网页实时出笔记。

带 --wav 时不走声卡，用 wav 按倍速模拟实时输入，便于在没有采集设备的环境验证链路。
"""

import argparse
import os
import threading
import time
import webbrowser

from app import live, store, vocab


def main():
    ap = argparse.ArgumentParser(description="实时跑团笔记")
    ap.add_argument("--title", default="实时跑团")
    ap.add_argument("--rulebook", default="coc7")
    ap.add_argument("--module", default="")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--wav", default="", help="用 wav 模拟实时输入")
    ap.add_argument("--speed", type=float, default=1.0, help="wav 模拟倍速")
    ap.add_argument("--profile", default="", help="命名声纹档案名，如 失乐园-第一车")
    ap.add_argument(
        "--input",
        choices=["mic", "cueboard"],
        default="mic",
        help="mic=声卡采集+声纹分离（默认）；cueboard=消费 Cueboard 按说话人分流的音频，不运行声纹分离模型",
    )
    ap.add_argument(
        "--cueboard-addr",
        default=os.environ.get("CUEBOARD_VOICE_ADDR", "127.0.0.1:8767"),
        help="Cueboard 语音分流地址（仅 --input cueboard 生效）",
    )
    args = ap.parse_args()

    store.init_db()
    clip = f"live_{int(time.time())}"
    session_id = store.get_or_create_session(
        args.title, f"live://{clip}", clip, args.rulebook, args.module
    )
    store.ensure_sections(session_id)
    vocab.set_context(session_id, args.rulebook, args.module)

    live.start(
        session_id,
        wav=args.wav,
        speed=args.speed,
        profile=args.profile,
        input_mode=args.input,
        cueboard_addr=args.cueboard_addr,
    )

    import uvicorn

    from app.server import create_app

    url = f"http://127.0.0.1:{args.port}"
    print(f"实时会话 {session_id}，打开 {url}", flush=True)
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    uvicorn.run(
        create_app(session_id, 1.0, live=True),
        host="127.0.0.1",
        port=args.port,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
