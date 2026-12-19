"""实时链路：采集声音、在线声纹、按静音切句、逐句转写入库，并按窗口生成笔记。"""

import base64
import json
import queue
import socket
import threading
import time

import numpy as np

from . import asr, capture, config, diarize, notes_engine, store

SR = capture.SR
BLOCK = capture.BLOCK
PRE_ROLL_BLOCKS = 8  # 0.4 秒预卷，避免切掉句首
MIN_SILENCE = 1.4
MIN_UTT = 0.7
MAX_UTT = 25.0
CONTINUE_GAP = 1.6


class Segmenter:
    """能量切句：带自适应噪声底，句尾静音超过阈值就切。"""

    def __init__(self):
        self.buf = np.zeros(0, dtype=np.float32)
        self.preroll = np.zeros(0, dtype=np.float32)
        self.start = 0.0
        self.speaking = False
        self.silence = 0.0
        self.noise = 0.01

    def push(self, block: np.ndarray, now: float, out: queue.Queue):
        rms = float(np.sqrt(np.mean(block ** 2)) + 1e-9)
        if not self.speaking:
            self.noise = 0.97 * self.noise + 0.03 * min(rms, self.noise * 4)
        voiced = rms > max(0.006, self.noise * 2.5)
        dur = len(block) / SR

        if not self.speaking:
            self.preroll = np.concatenate([self.preroll, block])[-PRE_ROLL_BLOCKS * BLOCK:]
            if voiced:
                self.speaking = True
                self.buf = self.preroll.copy()
                self.start = max(0.0, now - len(self.buf) / SR)
                self.silence = 0.0
                self.preroll = np.zeros(0, dtype=np.float32)
            return

        self.buf = np.concatenate([self.buf, block])
        self.silence = 0.0 if voiced else self.silence + dur
        if self.silence >= MIN_SILENCE or len(self.buf) / SR >= MAX_UTT:
            self._cut(out)

    def flush(self, out: queue.Queue):
        if self.speaking and len(self.buf) / SR >= MIN_UTT:
            self._cut(out)
        else:
            self.buf = np.zeros(0, dtype=np.float32)
            self.speaking = False

    def _cut(self, out: queue.Queue):
        if len(self.buf) / SR >= MIN_UTT:
            out.put((self.start, self.buf.copy()))
        self.buf = np.zeros(0, dtype=np.float32)
        self.speaking = False
        self.silence = 0.0
        self.preroll = np.zeros(0, dtype=np.float32)


class Transcriber(threading.Thread):
    """按顺序转写切好的句子；同一说话人短间隔续句直接并入上一句。"""

    def __init__(self, session_id: int, q: queue.Queue, done: threading.Event, speaker=None,
                 forced_speaker=None):
        super().__init__(daemon=True)
        self.session_id = session_id
        self.q = q
        self.done = done
        self.speaker = speaker
        # 按说话人分流时直接指定 speaker_id/name，不依赖声纹分离模型
        self.forced_speaker = forced_speaker
        self.last = None

    def run(self):
        while not self.done.is_set() or not self.q.empty():
            try:
                start, audio = self.q.get(timeout=0.5)
            except queue.Empty:
                if self.done.is_set():
                    break
                continue
            try:
                last = self.last
                prev_spk = None
                if self.forced_speaker is None:
                    if (
                        last is not None
                        and last["speaker"] is not None
                        and start - last["t_end"] <= CONTINUE_GAP + 0.2
                    ):
                        prev_spk = last["speaker"]
                for seg in asr.transcribe_array(audio, start, self.speaker, prev_speaker=prev_spk):
                    if self.forced_speaker is not None:
                        seg["speaker"] = self.forced_speaker["sid"]
                        seg["speaker_name"] = self.forced_speaker["name"]
                        seg["speaker_gender"] = ""
                        seg["speaker_conf"] = "ok"
                    self._handle(seg)
            except Exception as exc:
                print(f"[live] 转写失败：{exc}", flush=True)

    def _handle(self, seg):
        text = seg["text"].strip()
        if not text:
            return
        spk = seg.get("speaker")
        last = self.last
        if (
            last is not None
            and last["speaker"] == spk
            and seg["t_start"] - last["t_end"] <= CONTINUE_GAP
            and len(last["text"]) + len(text) <= 120
        ):
            store.extend_utterance(last["id"], text, max(last["t_end"], seg["t_end"]))
            last["text"] += text
            last["t_end"] = max(last["t_end"], seg["t_end"])
            return
        utt_id = store.insert_utterance(
            self.session_id,
            seg["t_start"],
            seg["t_end"],
            text,
            seg["asr_conf"],
            speaker_id=spk,
        )
        if self.forced_speaker is not None:
            store.ensure_speaker(self.session_id, spk)
            store.set_speaker_name(self.session_id, spk, self.forced_speaker["name"])
        elif spk is not None and self.speaker is not None:
            gender = self.speaker.gender_of(spk)
            if gender:
                store.set_speaker_gender(self.session_id, spk, gender)
            name = self.speaker.name_of(spk)
            if name:
                store.set_speaker_name_if_empty(self.session_id, spk, name)
        self.last = {"id": utt_id, "t_start": seg["t_start"], "t_end": seg["t_end"],
                     "text": text, "speaker": spk}
        tag = f"S{spk} " if spk is not None else ""
        print(f"[live] {seg['t_start']:.0f}s {tag}{text}", flush=True)


class NotesWorker(threading.Thread):
    """每 5 秒检查一次，把已经凑满的 120 秒窗口交给笔记引擎。

    采集可能先结束（wav 模拟），但转写还在补队列，所以这里不跟随停止事件。
    长时间没新内容时，对当前未满的窗口做一次「中场补写」，不标记完成。
    """

    def __init__(self, session_id: int):
        super().__init__(daemon=True)
        self.session_id = session_id
        self.window = 0.0
        self.last_end = 0.0
        self.partial_at = 0.0
        self.idle_since = time.monotonic()

    def run(self):
        while True:
            time.sleep(5)
            rows = store.list_utterances(self.session_id)
            if rows:
                cur = rows[-1]["t_end"]
                if cur > self.last_end:
                    self.last_end = cur
                    self.idle_since = time.monotonic()
            self._complete(rows)
            if time.monotonic() - self.idle_since >= config.LIVE_IDLE_FLUSH:
                self._partial(rows)
                self.idle_since = time.monotonic()

    def _batch(self, rows, w):
        return [u for u in rows if w <= u["t_start"] < w + notes_engine.WINDOW_SECONDS]

    def _complete(self, rows):
        if not rows:
            return
        last = rows[-1]["t_end"]
        while self.window + notes_engine.WINDOW_SECONDS <= last:
            w = self.window
            self.window += notes_engine.WINDOW_SECONDS
            if store.window_done(self.session_id, w):
                continue
            batch = self._batch(rows, w)
            if batch:
                notes_engine.process_window(
                    self.session_id, batch, w, w + notes_engine.WINDOW_SECONDS
                )

    def _partial(self, rows):
        if not rows or store.window_done(self.session_id, self.window):
            return
        # 没有新内容就不再重复补写
        if self.last_end <= self.partial_at:
            return
        self.partial_at = self.last_end
        batch = self._batch(rows, self.window)
        if batch:
            notes_engine.process_window(
                self.session_id,
                batch,
                self.window,
                self.window + notes_engine.WINDOW_SECONDS,
                mark=False,
            )


class CueboardSpeaker:
    """按说话人分流时，每个说话人独立维护切句、转写队列与固定身份。"""

    def __init__(self, sid: int, name: str, role: str, session_id: int, seg_done: threading.Event):
        self.sid = sid
        self.name = name
        self.role = role
        self.info = {"sid": sid, "name": name, "role": role}
        self.seg = Segmenter()
        self.queue = queue.Queue()
        self.transcriber = Transcriber(
            session_id, self.queue, seg_done, speaker=None, forced_speaker=self.info
        )
        self.transcriber.start()


def _parse_addr(addr: str):
    text = (addr or "127.0.0.1:8767").strip()
    if ":" in text:
        host, port = text.rsplit(":", 1)
        return host or "127.0.0.1", int(port)
    return "127.0.0.1", int(text)


def _cueboard_ingest(session_id: int, seg_done: threading.Event, stop: threading.Event, addr: str):
    """从 Cueboard 主持人桌面端 TCP 流读取按说话人分离的 16k PCM16。"""
    host, port = _parse_addr(addr)
    speakers: dict[str, CueboardSpeaker] = {}
    next_sid = 1
    t0 = time.monotonic()
    last_err = None

    def display_name(name: str, role: str, pid: str) -> str:
        value = (name or "").strip()
        if value:
            return value
        if role == "gm":
            return "主持人"
        return pid or "玩家"

    def get_speaker(pid: str, name: str, role: str) -> CueboardSpeaker:
        nonlocal next_sid
        sp = speakers.get(pid)
        shown = display_name(name, role, pid)
        if sp is None:
            sp = CueboardSpeaker(next_sid, shown, role, session_id, seg_done)
            next_sid += 1
            speakers[pid] = sp
            store.ensure_speaker(session_id, sp.sid)
            store.set_speaker_name(session_id, sp.sid, shown)
            print(f"[live] 新说话人 S{sp.sid} {shown} ({role})", flush=True)
        elif shown and shown != sp.name:
            sp.name = shown
            sp.info["name"] = shown
            store.set_speaker_name(session_id, sp.sid, shown)
        return sp

    def handle_message(msg: dict):
        kind = msg.get("type")
        if kind == "audio":
            pid = str(msg.get("id") or "")
            if not pid:
                return
            sp = get_speaker(pid, str(msg.get("name") or ""), str(msg.get("role") or "player"))
            try:
                raw = base64.b64decode(msg.get("pcm") or "")
            except Exception:
                return
            if len(raw) < 2 or len(raw) % 2:
                return
            block = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
            now = time.monotonic() - t0
            sp.seg.push(block, now, sp.queue)
        elif kind == "end":
            pid = str(msg.get("id") or "")
            sp = speakers.get(pid)
            if sp is not None:
                sp.seg.flush(sp.queue)
                sp.seg = Segmenter()

    while not stop.is_set():
        try:
            with socket.create_connection((host, port), timeout=3) as sock:
                sock.settimeout(1.0)
                print(f"[live] 已连接 Cueboard 音频流 {host}:{port}", flush=True)
                last_err = None
                buf = b""
                while not stop.is_set():
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buf += chunk
                    while b"\n" in buf:
                        line, buf = buf.split(b"\n", 1)
                        if not line.strip():
                            continue
                        try:
                            handle_message(json.loads(line.decode("utf-8", errors="ignore")))
                        except Exception as exc:
                            print(f"[live] Cueboard 音频包处理失败：{exc}", flush=True)
        except OSError as exc:
            message = str(exc)
            if message != last_err:
                last_err = message
                print(f"[live] Cueboard 音频流未就绪，等待重连：{message}", flush=True)
            time.sleep(1.5)
    for sp in speakers.values():
        try:
            sp.seg.flush(sp.queue)
        except Exception:
            pass
    seg_done.set()


def start(
    session_id: int,
    wav: str = "",
    speed: float = 1.0,
    profile: str = "",
    input_mode: str = "mic",
    cueboard_addr: str = "127.0.0.1:8767",
) -> threading.Event:
    """启动实时管线，返回停止事件。参数 profile 为命名声纹档案名。"""
    stop = threading.Event()
    audio_q = queue.Queue(maxsize=200)
    sentences = queue.Queue()
    # 提前加载模型，避免开口第一句等十秒
    print("[live] 加载转写模型...", flush=True)
    asr.get_model()
    if input_mode == "cueboard":
        # 可选链路：直接消费 Cueboard 按说话人分流好的音频，不需要声纹分离模型
        print("[live] 模型就绪，等待 Cueboard 按说话人音频流", flush=True)
        seg_done = threading.Event()
        NotesWorker(session_id).start()
        threading.Thread(
            target=_cueboard_ingest,
            args=(session_id, seg_done, stop, cueboard_addr),
            daemon=True,
        ).start()
        return stop
    profile_key = profile or config.SPEAKER_PROFILE
    tracker = diarize.SpeakerTracker(profile_key=profile_key) if diarize.available() else None
    if tracker is not None and tracker.has_profiles:
        print(f"[live] 声纹档案已加载：{profile_key}", flush=True)
    print("[live] 模型就绪，开始采集", flush=True)

    if wav:
        capture.start_wav(wav, audio_q, stop, speed)
    else:
        capture.start_devices(audio_q, stop)

    seg_done = threading.Event()
    Transcriber(session_id, sentences, seg_done, tracker).start()
    NotesWorker(session_id).start()

    def segment_loop():
        nonlocal tracker
        seg = Segmenter()
        fed = 0
        while True:
            if stop.is_set() and audio_q.empty():
                break
            try:
                block = audio_q.get(timeout=0.5)
            except queue.Empty:
                if stop.is_set():
                    break
                continue
            # 用音频时长而非墙钟，倍速模拟时时间轴才不会压缩
            fed += len(block)
            if tracker is not None:
                try:
                    tracker.push(block)
                except Exception as exc:
                    print(f"[live] 声纹追踪停止：{exc}", flush=True)
                    tracker = None
            seg.push(block, fed / SR, sentences)
        seg.flush(sentences)
        seg_done.set()

    threading.Thread(target=segment_loop, daemon=True).start()
    return stop
