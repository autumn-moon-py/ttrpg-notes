"""Qwen3-ASR 转写封装：带标点与字级时间戳，并结合声纹时间线做 turn 感知切句。

输出句子带 speaker 字段（在线声纹聚类编号），回放与实时链路共用。
"""

import bisect
import re
import threading
from collections import Counter
from pathlib import Path

import numpy as np
import zhconv

from . import config, diarize, vocab

_lock = threading.Lock()
_models = {}

_SENT_END = "。！？!?；;\n"
_PUNCT = set("，、；：。！？,.!?;:\"'“”‘’()（）《》【】[]…—-")
_MAX_SEG_CHARS = 120
_LONG_GAP = 2.5
_PAUSE_GATE = 0.12
_CONTINUE_GAP = 1.8
# 实时声纹复核：短句无结果时先合并相邻语音再分类，仍不可靠则继承前一句说话人
_SHORT_CTX_SEC = 1.0
_MERGE_GAP = 1.5
_MERGE_MAX_SEGS = 4
_MERGE_MAX_SEC = 6.0
_MERGE_SIM = 0.55
_MERGE_MARGIN = 0.10
# LLM 类 ASR 偶发整段复读，把连续重复 3 次以上的短语压成一次
_REPEAT_RE = re.compile(r"(.{2,40}?)\1{2,}")


def _clean(text: str) -> str:
    return vocab.apply_fixes(zhconv.convert(text.strip(), "zh-cn"))


def _content(ch: str) -> bool:
    return any(c.isalnum() or "\u4e00" <= c <= "\u9fff" for c in ch)


def _collapse_repeats(text: str) -> str:
    if len(text) < 8:
        return text
    prev = None
    while prev != text:
        prev = text
        text = _REPEAT_RE.sub(r"\1", text)
    return text


def _text_timeline(full_text: str, items, offset: float = 0.0):
    """把带标点的完整文本与字/词时间片对齐，得到逐字时间线。"""
    chars = []
    for tok, s, e in items:
        if not tok or tok.isspace():
            continue
        s, e = float(s) + offset, float(e) + offset
        if len(tok) == 1:
            chars.append((tok, s, e))
        else:
            step = max(0.0, (e - s) / len(tok))
            for i, ch in enumerate(tok):
                chars.append((ch, s + i * step, s + (i + 1) * step))

    out = []
    j = 0
    last_t = chars[0][1] if chars else offset
    for ch in full_text:
        if ch.isspace():
            out.append((ch, last_t, last_t))
            continue
        if ch in _PUNCT:
            out.append((ch, last_t, last_t))
            continue
        if j < len(chars) and chars[j][0] == ch:
            c, s, e = chars[j]
            j += 1
            last_t = e
            out.append((c, s, e))
            continue
        found = -1
        for k in range(j, min(j + 5, len(chars))):
            if chars[k][0] == ch:
                found = k
                break
        if found >= 0:
            c, s, e = chars[found]
            j = found + 1
            last_t = e
            out.append((c, s, e))
        else:
            out.append((ch, last_t, last_t))
    return out


def _attach_speakers(tl, tracker):
    """给逐字时间线补上说话人编号；标点/空格继承前一个字的说话人。"""
    out = []
    prev_spk = None
    for ch, s, e in tl:
        mid = (s + e) / 2
        if ch.isspace() or ch in _PUNCT:
            spk = prev_spk
            if spk is None and tracker is not None:
                spk = tracker.speaker_at(mid)
        else:
            spk = tracker.speaker_at(mid) if tracker is not None else None
            if spk is None:
                spk = prev_spk
            else:
                prev_spk = spk
        out.append({"ch": ch, "s": s, "e": e, "spk": spk})
    return out


def _build_segments(chars, max_chars: int = _MAX_SEG_CHARS):
    """停顿门控换人切分 + 标点切句 + 同说话人续句合并。"""
    if not chars:
        return []
    content_chars = [(i, x) for i, x in enumerate(chars) if _content(x["ch"])]
    c_times = [x["s"] for _, x in content_chars]

    def spks_in(t0, t1):
        a = bisect.bisect_left(c_times, t0)
        b = bisect.bisect_right(c_times, t1)
        return [x["spk"] for _, x in content_chars[a:b] if x["spk"] is not None]

    # 有停顿/标点的位置才考虑换人，并用前后窗口确认新说话人稳定，避免切在词中间
    bounds = set()
    for k in range(1, len(content_chars)):
        j, a = content_chars[k - 1]
        i, b = content_chars[k]
        between = chars[j + 1:i]
        gap = b["s"] - a["e"]
        if gap < _PAUSE_GATE and not any(c["ch"].isspace() or c["ch"] in _PUNCT for c in between):
            continue
        prev_spks = spks_in(a["s"] - 1.2, a["s"])
        next_spks = spks_in(b["s"], b["s"] + 1.2)
        next_first = spks_in(b["s"], b["s"] + 0.8)
        if len(prev_spks) < 2 or len(next_spks) < 2:
            continue
        sp = Counter(prev_spks).most_common(1)[0][0]
        sn = Counter(next_spks).most_common(1)[0][0]
        sn0 = Counter(next_first).most_common(1)[0][0] if next_first else sn
        if sp != sn and sn == sn0:
            bounds.add(i)

    segs = []
    buf = []
    t_start = None
    last_spoken = None

    def flush():
        nonlocal buf, t_start, last_spoken
        raw = _collapse_repeats("".join(x["ch"] for x in buf).strip())
        if raw and t_start is not None and _content(raw):
            spks = [x["spk"] for x in buf if _content(x["ch"]) and x["spk"] is not None]
            spk = Counter(spks).most_common(1)[0][0] if spks else None
            end = max(last_spoken if last_spoken is not None else t_start, t_start + 0.05)
            segs.append(
                {
                    "t_start": round(t_start, 3),
                    "t_end": round(end, 3),
                    "text": _clean(raw),
                    "asr_conf": 0.0,
                    "speaker": int(spk) if spk is not None else None,
                }
            )
        buf, t_start, last_spoken = [], None, None

    for i, x in enumerate(chars):
        ch = x["ch"]
        if ch.isspace():
            if buf:
                buf.append(x)
            continue
        if ch in _SENT_END:
            if not buf:
                t_start = x["s"]
            buf.append(x)
            flush()
            continue
        if ch in _PUNCT:
            if buf:
                buf.append(x)
            continue
        if buf:
            if i in bounds:
                flush()
            elif last_spoken is not None and x["s"] - last_spoken > _LONG_GAP:
                flush()
            elif sum(1 for b in buf if _content(b["ch"])) >= max_chars:
                flush()
        if not buf:
            t_start = x["s"]
        buf.append(x)
        last_spoken = max(last_spoken if last_spoken is not None else x["e"], x["e"])
    flush()

    # <4 字碎片并入相邻同说话人句
    out = []
    for seg in segs:
        n = sum(1 for c in seg["text"] if _content(c))
        if (
            out
            and n < 4
            and out[-1]["speaker"] == seg["speaker"]
            and seg["t_start"] - out[-1]["t_end"] < 2.5
        ):
            out[-1]["text"] += seg["text"]
            out[-1]["t_end"] = seg["t_end"]
        else:
            out.append(seg)

    # 同一说话人且前句无句末标点的短间隔续句合并，消除声纹抖动造成的拆句
    merged = []
    for seg in out:
        if (
            merged
            and merged[-1]["speaker"] == seg["speaker"]
            and seg["t_start"] - merged[-1]["t_end"] <= _CONTINUE_GAP
            and merged[-1]["text"].strip()[-1:] not in set("。！？!?")
        ):
            merged[-1]["text"] += seg["text"]
            merged[-1]["t_end"] = max(merged[-1]["t_end"], seg["t_end"])
        else:
            merged.append(seg)
    return [s for s in merged if s["text"]]


def _attach_gender(segs, tracker):
    for seg in segs:
        spk = seg.get("speaker")
        seg["speaker_gender"] = tracker.gender_of(spk) if tracker is not None and spk is not None else ""
        seg["speaker_name"] = tracker.name_of(spk) if tracker is not None and spk is not None else ""
    return segs


def _segments_from_items(text: str, items, offset: float, tracker):
    tl = _text_timeline(text, items, offset)
    return _build_segments(_attach_speakers(tl, tracker))


def _segments_from_text(text: str, t_start: float, t_end: float, tracker):
    """没有字级时间片时的兜底：按文本长度线性铺开时间，再正常分句。"""
    text = _collapse_repeats(text.strip())
    if not text:
        return []
    span = max(t_end - t_start, 0.05)
    step = span / max(len(text), 1)
    tl = [(ch, t_start + i * step, t_start + (i + 1) * step) for i, ch in enumerate(text)]
    return _build_segments(_attach_speakers(tl, tracker))


def _refine_speakers(segs, audio, offset: float, tracker, prev_speaker=None):
    """逐句用整段音频复核声纹；单句无结果时拼接相邻语音再分类，仍无结果则继承上下文。"""
    if tracker is None or not getattr(tracker, "has_profiles", False):
        return segs
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    sr = 16000
    infos = []
    for seg in segs:
        a = max(0, int((seg["t_start"] - offset) * sr))
        b = min(len(audio), int((seg["t_end"] - offset) * sr))
        dur = max(0.0, seg["t_end"] - seg["t_start"])
        if b - a >= int(0.5 * sr):
            lab, sim, margin = tracker.classify_detail(audio[a:b])
        else:
            lab, sim, margin = None, 0.0, 0.0
        infos.append({"a": a, "b": b, "dur": dur, "label": lab, "sim": sim, "margin": margin})

    def weak(info):
        # 只把 1 秒内且声纹无结果的短句当作不可靠；长句和低相似度长句仍保留原滑窗结果
        return info["label"] is None and info["dur"] < _SHORT_CTX_SEC

    resolved = {}
    n = len(segs)
    i = 0
    while i < n:
        if not weak(infos[i]):
            if infos[i]["label"] is not None:
                resolved[i] = infos[i]["label"]
            i += 1
            continue
        # 连续弱短句拼成更长的语音再分类，需较高置信才采用
        j = i
        while j + 1 < n and weak(infos[j + 1]):
            gap = segs[j + 1]["t_start"] - segs[j]["t_end"]
            span = segs[j + 1]["t_end"] - segs[i]["t_start"]
            count = j + 1 - i + 1
            if gap > _MERGE_GAP or span > _MERGE_MAX_SEC or count > _MERGE_MAX_SEGS:
                break
            j += 1
        if j > i:
            a, b = infos[i]["a"], infos[j]["b"]
            if b - a >= int(0.5 * sr):
                lab, sim, margin = tracker.classify_detail(audio[a:b])
                if lab is not None and sim >= _MERGE_SIM and margin >= _MERGE_MARGIN:
                    for k in range(i, j + 1):
                        resolved[k] = lab
                    i = j + 1
                    continue
        i += 1

    last_spk = prev_speaker
    for k, seg in enumerate(segs):
        if k in resolved:
            spk = resolved[k]
        elif weak(infos[k]):
            spk = None
            # 单句无结果：先借相邻后句的语音一起分类，仍不可靠则跟随前一句
            if k + 1 < n and segs[k + 1]["t_start"] - seg["t_end"] <= _MERGE_GAP:
                a, b = infos[k]["a"], infos[k + 1]["b"]
                if b - a >= int(0.5 * sr):
                    lab, sim, margin = tracker.classify_detail(audio[a:b])
                    if lab is not None and sim >= _MERGE_SIM and margin >= _MERGE_MARGIN:
                        spk = lab
            if spk is None:
                spk = last_spk if last_spk is not None else seg.get("speaker")
        else:
            spk = infos[k]["label"] if infos[k]["label"] is not None else seg.get("speaker")
        seg["speaker"] = spk
        seg["speaker_sim"] = round(float(infos[k]["sim"]), 3)
        seg["speaker_conf"] = "weak" if weak(infos[k]) else "ok"
        if spk is not None:
            last_spk = spk
    return segs


def _guarded(segments):
    """连续完全相同的长句只保留第一条，过滤 ASR 在静音或噪声段的复读。"""
    prev = None
    for seg in segments:
        text = seg["text"]
        if not text:
            continue
        if text == prev and len(text) > 6:
            continue
        prev = text
        yield seg


def _wav_duration(path) -> float:
    try:
        import soundfile as sf

        return float(sf.info(str(path)).duration)
    except Exception:
        return 0.0


# ---------------- Qwen3-ASR ----------------

def _qwen_model():
    with _lock:
        if "qwen3" not in _models:
            if not config.QWEN3_ASR_DIR.exists():
                raise FileNotFoundError(f"缺少 Qwen3-ASR 模型目录：{config.QWEN3_ASR_DIR}")
            import torch
            from qwen_asr import Qwen3ASRModel

            dtype = getattr(torch, config.QWEN3_DTYPE, torch.float16)
            kwargs = dict(
                dtype=dtype,
                device_map=config.QWEN3_DEVICE,
                max_inference_batch_size=4,
                max_new_tokens=1536,
            )
            if config.QWEN3_ALIGNER_DIR.exists():
                kwargs["forced_aligner"] = str(config.QWEN3_ALIGNER_DIR)
                kwargs["forced_aligner_kwargs"] = dict(dtype=dtype, device_map=config.QWEN3_DEVICE)
            _models["qwen3"] = Qwen3ASRModel.from_pretrained(str(config.QWEN3_ASR_DIR), **kwargs)
        return _models["qwen3"]


def get_model():
    return _qwen_model()


def _qwen_run(audio):
    """返回 (完整文本, [(字/词, 起始秒, 结束秒)])。"""
    model = _qwen_model()
    ctx = vocab.asr_context() if config.ASR_USE_TERMS else ""
    aligned = model.forced_aligner is not None
    res = model.transcribe(
        audio=audio,
        context=ctx,
        language="Chinese",
        return_time_stamps=aligned,
    )
    r = res[0]
    text = (r.text or "").strip()
    items = []
    ts = getattr(r, "time_stamps", None)
    if ts is not None:
        for it in getattr(ts, "items", ts):
            if isinstance(it, dict):
                tok, s, e = it.get("text", ""), it.get("start_time", 0.0), it.get("end_time", 0.0)
            else:
                tok, s, e = it.text, it.start_time, it.end_time
            items.append((tok, float(s), float(e)))
    return text, items


def _audio_speaker_tracker(wav_path: Path, speakers: int = 0, profile_key: str = ""):
    if not diarize.available():
        return None
    try:
        return diarize.analyze_wav(wav_path, target_speakers=speakers, profile_key=profile_key)
    except Exception as exc:
        print(f"[asr] 声纹分析失败：{exc}", flush=True)
        return None


def transcribe(wav_path: Path, speakers: int = 0, profile_key: str = ""):
    """整段回放转写：Qwen3-ASR 出文本与时间戳，声纹性别约束聚类给说话人，turn 感知切句。"""
    wav_path = Path(wav_path)
    text, items = _qwen_run(str(wav_path))
    if not text:
        return _guarded([])
    tracker = _audio_speaker_tracker(wav_path, speakers, profile_key)
    if items:
        segs = _segments_from_items(text, items, 0.0, tracker)
    else:
        segs = _segments_from_text(text, 0.0, _wav_duration(wav_path), tracker)
    segs = _attach_gender(segs, tracker)
    return _guarded(segs)


def transcribe_array(audio, offset: float = 0.0, speaker=None, prev_speaker=None):
    """实时链路转写内存里的 16k 单声道 float32 音频，speaker 为在线声纹追踪器。"""
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    text, items = _qwen_run((audio, 16000))
    if not text:
        return _guarded([])
    if items:
        segs = _segments_from_items(text, items, offset, speaker)
    else:
        segs = _segments_from_text(text, offset, offset + len(audio) / 16000.0, speaker)
    segs = _refine_speakers(segs, audio, offset, speaker, prev_speaker=prev_speaker)
    segs = _attach_gender(segs, speaker)
    return _guarded(segs)
