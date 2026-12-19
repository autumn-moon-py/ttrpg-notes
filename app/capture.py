"""实时音频采集：麦克风与系统声（WASAPI 回环）混成一路 16k 单声道。"""

import queue
import threading
import time

import numpy as np

SR = 16000
BLOCK = 800  # 50ms


class _Source(threading.Thread):
    def __init__(self, name, opener, out, stop):
        super().__init__(daemon=True)
        self.name = name
        self.opener = opener
        self.out = out
        self.stop = stop

    def run(self):
        try:
            with self.opener() as rec:
                while not self.stop.is_set():
                    data = rec.record(numframes=BLOCK)
                    self.out.put(np.asarray(data, dtype=np.float32).reshape(-1))
        except Exception as exc:  # 设备被占用或不存在时只报一次
            print(f"[capture] {self.name} 停止：{exc}", flush=True)


def mix_blocks(mic_q, loop_q, out_q, stop):
    """把两路按固定节奏混合；某一路缺数据时补静音，避免拖慢另一路。"""
    while not stop.is_set():
        parts = []
        for q in (mic_q, loop_q):
            try:
                parts.append(q.get(timeout=0.2))
            except queue.Empty:
                parts.append(np.zeros(BLOCK, dtype=np.float32))
        n = min(len(p) for p in parts)
        if n == 0:
            continue
        mixed = np.clip(parts[0][:n] + parts[1][:n], -1.0, 1.0)
        out_q.put(mixed)


def start_devices(out_q, stop):
    """启动麦克风与系统声两路采集，返回线程列表。"""
    import soundcard as sc

    speaker = sc.default_speaker()
    mic_q = queue.Queue(maxsize=50)
    loop_q = queue.Queue(maxsize=50)
    sources = [
        _Source(
            "麦克风",
            lambda: sc.default_microphone().recorder(samplerate=SR, channels=1),
            mic_q,
            stop,
        ),
        _Source(
            "系统声",
            lambda: sc.get_microphone(speaker.name, include_loopback=True).recorder(
                samplerate=SR, channels=1
            ),
            loop_q,
            stop,
        ),
    ]
    for s in sources:
        s.start()
    mixer = threading.Thread(
        target=mix_blocks, args=(mic_q, loop_q, out_q, stop), daemon=True
    )
    mixer.start()
    return sources + [mixer]


def start_wav(path, out_q, stop, speed: float = 1.0):
    """把 wav 按实时节奏喂进管线，用于没有采集设备时验证整条链路。"""
    import wave

    def run():
        with wave.open(path, "rb") as f:
            if f.getnchannels() != 1 or f.getframerate() != SR or f.getsampwidth() != 2:
                print("[wav] 需要 16k 单声道 16bit wav", flush=True)
                return
            while not stop.is_set():
                raw = f.readframes(BLOCK)
                if not raw:
                    break
                data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
                out_q.put(data)
                time.sleep(BLOCK / SR / max(speed, 0.1))
        stop.set()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return [t]
