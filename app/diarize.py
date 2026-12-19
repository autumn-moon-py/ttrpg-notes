"""在线说话人声纹：CAM++ 嵌入 + 基频性别分析 + 聚类。

实时链路用带性别门控的在线质心聚类；回放链路收集全段窗级嵌入后按性别分组聚类，
避免男女声被合并，并可用轮廓系数自动估计说话人数（也可用 SPEAKER_COUNT / --speakers 指定）。
"""

import statistics
import threading
from collections import Counter
from pathlib import Path

import numpy as np

from . import config, store

DIAR_DIR = config.MODELS / "diar"
EMB_MODEL = DIAR_DIR / "3dspeaker_speech_campplus_sv_zh-cn_16k-common.onnx"

SR = 16000
WINDOW_SEC = 1.5
HOP_SEC = 0.5
MIN_RMS = 0.003
MALE_MAX_F0 = 160.0
FEMALE_MIN_F0 = 185.0
K_PENALTY = 0.008
MIN_CLUSTER_SHARE = 0.08

_ex = None
_ex_lock = threading.Lock()
PROFILE_FILE = config.DATA / "speaker_profiles.json"


def available() -> bool:
    return EMB_MODEL.exists()


def load_profiles(profile_key: str):
    """读取人工命名过的声纹档案：[{label, name, gender, centroid}]。"""
    if not profile_key or not PROFILE_FILE.exists():
        return []
    try:
        import json

        data = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
        return data.get(profile_key, {}).get("speakers", [])
    except Exception:
        return []


def _extractor():
    global _ex
    with _ex_lock:
        if _ex is None:
            import sherpa_onnx

            cfg = sherpa_onnx.SpeakerEmbeddingExtractorConfig(
                model=str(EMB_MODEL),
                num_threads=max(1, config.SPEAKER_THREADS),
                debug=False,
                provider="cpu",
            )
            _ex = sherpa_onnx.SpeakerEmbeddingExtractor(cfg)
        return _ex


def _embed(seg: np.ndarray):
    try:
        ex = _extractor()
        stream = ex.create_stream()
        stream.accept_waveform(SR, seg)
        stream.input_finished()
        e = np.array(ex.compute(stream), dtype=np.float32)
        n = float(np.linalg.norm(e))
        return e / n if n > 1e-6 else None
    except Exception:
        return None


def _pitch(seg: np.ndarray):
    """用 Praat/parselmouth 估计 1.5 秒窗的基频中位数，用于性别约束。"""
    try:
        import parselmouth

        snd = parselmouth.Sound(seg, sampling_frequency=SR)
        pitch = snd.to_pitch(time_step=0.01, pitch_floor=60, pitch_ceiling=400)
        vals = pitch.selected_array["frequency"]
        vals = vals[vals > 0]
        if len(vals) < 8:
            return None
        return float(np.median(vals))
    except Exception:
        return None


def _gender(f0):
    if f0 is None:
        return "u"
    if f0 < MALE_MAX_F0:
        return "m"
    if f0 > FEMALE_MIN_F0:
        return "f"
    return "u"


def _gender_cn(g):
    return "男" if g == "m" else ("女" if g == "f" else "")


def _majority_gender(vals):
    c = Counter(v for v in vals if v in ("m", "f"))
    if not c:
        return "u"
    return "m" if c["m"] >= c["f"] else "f"


class SpeakerTracker:
    """声纹时间线统一接口：speaker_at / majority / turns / gender_of。"""

    def __init__(self, threshold: float | None = None, max_speakers: int | None = None,
                 profile_key: str = ""):
        self.threshold = config.SPEAKER_THRESHOLD if threshold is None else float(threshold)
        self.max_speakers = config.SPEAKER_MAX if max_speakers is None else int(max_speakers)
        self._win = int(WINDOW_SEC * SR)
        self._hop = int(HOP_SEC * SR)
        self._buf = np.zeros(0, dtype=np.float32)
        self._base = 0
        self.centroids: list[np.ndarray] = []
        self.counts: list[int] = []
        self.votes: list[list[int]] = []
        self.times: list[float] = []
        self.raw: list[int | None] = []
        self.valid: list[bool] = []
        self.labels: list[int | None] = []
        self.f0s: list[float | None] = []
        self.cluster_genders: dict[int, str] = {}
        self.cluster_names: dict[int, str] = {}
        self._lock = threading.RLock()
        self._ready = available()

        # 有命名声纹档案时直接做闭集说话人识别，而不是在线无监督聚类
        self._profile_mode = False
        profiles = load_profiles(profile_key)
        if profiles and len(profiles) >= 2:
            for p in profiles:
                vec = np.asarray(p.get("centroid", []), dtype=np.float32)
                if vec.size == 0:
                    continue
                vec = vec / (np.linalg.norm(vec) + 1e-9)
                k = len(self.centroids)
                self.centroids.append(vec)
                self.counts.append(0)
                self.votes.append([0, 0])
                self.cluster_genders[k] = p.get("gender") or "u"
                self.cluster_names[k] = p.get("name", "")
            if len(self.centroids) >= 2:
                self._profile_mode = True

    @property
    def has_profiles(self) -> bool:
        return self._profile_mode

    def classify_detail(self, samples):
        """整段音频匹配档案，返回 (label, sim, margin)；未启用档案或相似度过低时 label 为 None。"""
        if not self._profile_mode:
            return None, 0.0, 0.0
        samples = np.asarray(samples, dtype=np.float32).reshape(-1)
        if samples.size < int(0.5 * SR):
            return None, 0.0, 0.0
        e = _embed(samples)
        if e is None:
            return None, 0.0, 0.0
        f0 = _pitch(samples)
        g = _gender(f0)
        cands = [k for k in range(len(self.centroids))
                 if g == "u" or self.cluster_genders.get(k, "u") in ("u", g)]
        if not cands:
            cands = list(range(len(self.centroids)))
        sims = sorted([(float(e @ self.centroids[k]), k) for k in cands], reverse=True)
        sim, k = sims[0]
        margin = sim - (sims[1][0] if len(sims) > 1 else 0.0)
        if sim < 0.20:
            return None, sim, margin
        return int(k), sim, margin

    def classify_audio(self, samples):
        """用整段音频做一次声纹识别，返回档案编号；不可靠时返回 None。"""
        label, _, _ = self.classify_detail(samples)
        return label

    def push(self, block):
        """实时流：喂入任意长度的 16k 单声道 float32 音频块。"""
        if not self._ready:
            return
        block = np.asarray(block, dtype=np.float32).reshape(-1)
        if block.size == 0:
            return
        with self._lock:
            self._buf = np.concatenate([self._buf, block])
            while len(self._buf) >= self._win:
                window = self._buf[: self._win]
                center = (self._base + self._win / 2) / SR
                self._process(window, center)
                self._buf = self._buf[self._hop:]
                self._base += self._hop

    def _process(self, window: np.ndarray, center: float):
        rms = float(np.sqrt(np.mean(window ** 2)))
        label = None
        f0 = None
        ok = False
        if rms >= MIN_RMS:
            f0 = _pitch(window)
            e = _embed(window)
            if e is not None:
                g = _gender(f0)
                if self._profile_mode:
                    cand = [k for k in range(len(self.centroids))
                            if g == "u" or self.cluster_genders.get(k, "u") in ("u", g)]
                    if not cand:
                        cand = list(range(len(self.centroids)))
                    sims = sorted([(float(e @ self.centroids[j]), j) for j in cand], reverse=True)
                    best, k = sims[0]
                    margin = best - (sims[1][0] if len(sims) > 1 else 0.0)
                    if best >= 0.20:
                        label = k
                        ok = True
                        # 高置信时缓慢自适应，吸收本场录音的通道差异
                        if best >= 0.55 and margin >= 0.10:
                            n = min(self.counts[k], 40)
                            c = (self.centroids[k] * n + e) / (n + 1)
                            self.centroids[k] = c / (np.linalg.norm(c) + 1e-9)
                            self.counts[k] = n + 1
                else:
                    if self.centroids:
                        cand = []
                        for j, (m, f) in enumerate(self.votes):
                            maj = "m" if m > f else ("f" if f > m else "u")
                            if g == "u" or maj == "u" or maj == g:
                                cand.append(j)
                        if not cand:
                            cand = list(range(len(self.centroids)))
                        best, k = max((float(e @ self.centroids[j]), j) for j in cand)
                    else:
                        best, k = -1.0, -1
                    if k >= 0 and best >= self.threshold:
                        n = self.counts[k]
                        c = (self.centroids[k] * n + e) / (n + 1)
                        self.centroids[k] = c / (np.linalg.norm(c) + 1e-9)
                        self.counts[k] = n + 1
                        label = k
                    elif len(self.centroids) < self.max_speakers:
                        self.centroids.append(e.copy())
                        self.counts.append(1)
                        self.votes.append([0, 0])
                        label = len(self.centroids) - 1
                    elif k >= 0:
                        label = k
                    if label is not None:
                        if g == "m":
                            self.votes[label][0] += 1
                        elif g == "f":
                            self.votes[label][1] += 1
                    ok = True
        self.times.append(center)
        self.raw.append(label)
        self.valid.append(ok)
        self.f0s.append(f0)
        recent = [self.raw[j] for j in range(max(0, len(self.raw) - 3), len(self.raw)) if self.valid[j]]
        if recent:
            cur = Counter(recent).most_common(1)[0][0]
        elif self.labels:
            cur = self.labels[-1]
        else:
            cur = label
        self.labels.append(cur)
        self._refresh_genders()

    def _refresh_genders(self):
        if self._profile_mode:
            return
        genders = {}
        for k in range(len(self.votes)):
            m, f = self.votes[k]
            genders[k] = "m" if m > f else ("f" if f > m else "u")
        self.cluster_genders = genders

    def finalize(self):
        """离线兜底平滑（在线路径也可调用）。"""
        with self._lock:
            if not self.raw:
                return self
            labels = []
            for i in range(len(self.raw)):
                idx = [
                    self.raw[j]
                    for j in range(max(0, i - 2), min(len(self.raw), i + 3))
                    if self.valid[j]
                ]
                if idx:
                    cur = Counter(idx).most_common(1)[0][0]
                elif labels:
                    cur = labels[-1]
                else:
                    cur = None
                labels.append(cur)
            first = next((x for x in labels if x is not None), None)
            self.labels = [first if x is None else x for x in labels]
            self._refresh_genders()
        return self

    def speaker_at(self, t: float):
        if not self.times:
            return None
        with self._lock:
            idx = int(round((t - self.times[0]) / HOP_SEC))
            idx = max(0, min(len(self.labels) - 1, idx))
            val = self.labels[idx]
            if val is not None:
                return val
            for j in range(idx, -1, -1):
                if self.labels[j] is not None:
                    return self.labels[j]
            for j in range(idx + 1, len(self.labels)):
                if self.labels[j] is not None:
                    return self.labels[j]
            return None

    def majority(self, t0: float, t1: float):
        """统计时间区间内出现最多的说话人。"""
        if not self.times:
            return None
        with self._lock:
            if t1 <= t0:
                t1 = t0 + 0.2
            first = self.times[0]
            i0 = max(0, int(round((t0 - first) / HOP_SEC)))
            i1 = min(len(self.labels) - 1, int(round((t1 - first) / HOP_SEC)))
            if i1 < i0:
                i0 = i1 = max(0, min(len(self.labels) - 1, i0))
            vals = [self.labels[i] for i in range(i0, i1 + 1) if self.labels[i] is not None]
            if not vals:
                return self.speaker_at((t0 + t1) / 2)
            return Counter(vals).most_common(1)[0][0]

    def gender_of(self, label) -> str:
        if label is None:
            return ""
        g = self.cluster_genders.get(int(label), "u")
        return _gender_cn(g)

    def name_of(self, label) -> str:
        if label is None:
            return ""
        return self.cluster_names.get(int(label), "")

    def turns(self):
        with self._lock:
            times = list(self.times)
            labels = list(self.labels)
        if not times:
            return []
        out = []
        for t, lab in zip(times, labels):
            if lab is None:
                continue
            s = max(0.0, t - HOP_SEC / 2)
            e = t + HOP_SEC / 2
            if out and out[-1]["speaker"] == lab:
                out[-1]["end"] = round(e, 3)
            else:
                out.append({"start": round(s, 3), "end": round(e, 3), "speaker": int(lab)})
        return out

    @property
    def speaker_count(self) -> int:
        return len(self.centroids)


def _offline_cluster(embs, f0s, target: int, max_k: int):
    """按性别分组的 KMeans，并用轮廓系数选总人数；返回 (labels, centers, genders)。"""
    from sklearn.cluster import KMeans
    from sklearn.metrics import silhouette_score

    embs = np.asarray(embs, dtype=np.float32)
    gender = np.array([_gender(x) for x in f0s])
    nm, nf = int((gender == "m").sum()), int((gender == "f").sum())
    rng = np.random.default_rng(0)
    sample = rng.choice(len(embs), size=min(len(embs), 1200), replace=False)

    def build(km, kf):
        lab = np.full(len(embs), -1)
        centers = []
        for g, k in (("m", km), ("f", kf)):
            mask = gender == g
            if k <= 0 or mask.sum() == 0:
                continue
            kk = min(k, int(mask.sum()))
            mdl = KMeans(n_clusters=kk, n_init=4, random_state=0).fit(embs[mask])
            lab[mask] = mdl.labels_ + len(centers)
            centers.extend(mdl.cluster_centers_)
        if centers:
            C = np.array(centers, dtype=np.float32)
            C = C / (np.linalg.norm(C, axis=1, keepdims=True) + 1e-9)
            rest = np.where(lab == -1)[0]
            if len(rest):
                lab[rest] = (embs[rest] @ C.T).argmax(axis=1)
        return lab, centers

    if len(embs) < 8:
        lab, centers = build(1 if nm else 0, 1 if nf else 0)
        return lab, centers, gender

    cands = []
    ks = [target] if target > 0 else range(2, max_k + 1)
    for K in ks:
        for km in range(0, K + 1):
            kf = K - km
            if nm > 5 and km == 0:
                continue
            if nf > 5 and kf == 0:
                continue
            if km > 0 and nm < km * 3:
                continue
            if kf > 0 and nf < kf * 3:
                continue
            if km == 0 and kf == 0:
                continue
            lab, centers = build(km, kf)
            total = len(set(lab.tolist()))
            if total < 2:
                score = -1.0
            else:
                score = silhouette_score(embs[sample], lab[sample], metric="cosine")
            sizes = np.bincount(lab)
            adj = score - K_PENALTY * total
            if sizes.min() / len(lab) < MIN_CLUSTER_SHARE:
                adj -= 0.5
            cands.append((adj, score, total, lab, centers))
    # 分数接近时优先人数较少的方案
    best = max(cands, key=lambda x: (round(x[0], 3), -x[2]))
    lab, centers = best[3], best[4]
    genders = []
    for k in range(best[2]):
        idx = np.where(lab == k)[0]
        genders.append(_majority_gender([_gender(f0s[i]) for i in idx]))
    return lab, centers, genders


def _analyze_offline(audio, sr, threshold, max_speakers, target_speakers, profile_key=""):
    tracker = SpeakerTracker(threshold=threshold, max_speakers=max_speakers)
    if not tracker._ready:
        return tracker
    win, hop = tracker._win, tracker._hop
    times, embs, f0s, valid = [], [], [], []
    for st in range(0, len(audio) - win + 1, hop):
        seg = audio[st:st + win]
        t = (st + win / 2) / SR
        times.append(t)
        if float(np.sqrt(np.mean(seg ** 2))) < MIN_RMS:
            embs.append(None)
            f0s.append(None)
            valid.append(False)
            continue
        e = _embed(seg)
        if e is None:
            embs.append(None)
            f0s.append(None)
            valid.append(False)
            continue
        embs.append(e)
        f0s.append(_pitch(seg))
        valid.append(True)

    valid_idx = [i for i, ok in enumerate(valid) if ok]
    if not valid_idx:
        tracker.times = times
        tracker.labels = [None] * len(times)
        tracker.raw = [None] * len(times)
        tracker.valid = valid
        tracker.f0s = f0s
        return tracker

    ve = [embs[i] for i in valid_idx]
    vf = [f0s[i] for i in valid_idx]
    target = target_speakers if target_speakers and target_speakers > 0 else config.SPEAKER_COUNT

    # 有命名声纹档案时直接按档案做说话人识别，避免无监督聚类把声音相近的人合并
    use_profiles = []
    for p in load_profiles(profile_key):
        vec = np.asarray(p.get("centroid", []), dtype=np.float32)
        if vec.shape != ve[0].shape or len(vec) == 0:
            continue
        vec = vec / (np.linalg.norm(vec) + 1e-9)
        use_profiles.append({
            "name": p.get("name", ""),
            "gender": p.get("gender") or "u",
            "vec": vec,
        })

    names = {}
    if len(use_profiles) >= 2:
        K = len(use_profiles)
        raw = [None] * len(times)
        for j, i in enumerate(valid_idx):
            e = embs[i]
            g = _gender(f0s[i])
            cands = [k for k, p in enumerate(use_profiles)
                     if g == "u" or p["gender"] == g]
            if not cands:
                cands = list(range(K))
            best = max(cands, key=lambda k: float(e @ use_profiles[k]["vec"]))
            raw[i] = best
        centers = [p["vec"] for p in use_profiles]
        vgenders = [p["gender"] for p in use_profiles]
        names = {k: use_profiles[k]["name"] for k in range(K)}
    else:
        try:
            vlab, centers, vgenders = _offline_cluster(ve, vf, target, max_speakers or config.SPEAKER_MAX)
        except Exception as exc:
            print(f"[diarize] 离线聚类回退到在线算法：{exc}", flush=True)
            fallback = SpeakerTracker(threshold=threshold, max_speakers=max_speakers)
            step = hop
            for i in range(0, len(audio), step):
                fallback.push(audio[i:i + step])
            return fallback.finalize()
        K = len(centers)
        raw = [None] * len(times)
        for j, i in enumerate(valid_idx):
            raw[i] = int(vlab[j])

    # 居中平滑：±2 个有效窗的众数
    smoothed = []
    for i in range(len(times)):
        idx = [raw[j] for j in range(max(0, i - 2), min(len(times), i + 3)) if valid[j] and raw[j] is not None]
        if idx:
            cur = Counter(idx).most_common(1)[0][0]
        elif smoothed:
            cur = smoothed[-1]
        else:
            cur = None
        smoothed.append(cur)
    first = next((x for x in smoothed if x is not None), 0)
    smoothed = [first if x is None else x for x in smoothed]

    counts = Counter(raw[i] for i in valid_idx if raw[i] is not None)
    tracker.times = times
    tracker.raw = raw
    tracker.valid = valid
    tracker.f0s = f0s
    tracker.labels = smoothed
    tracker.centroids = [np.asarray(c, dtype=np.float32) / (np.linalg.norm(c) + 1e-9) for c in centers]
    tracker.counts = [int(counts.get(k, 0)) for k in range(K)]
    tracker.votes = [[0, 0] for _ in range(K)]
    tracker.cluster_genders = {k: vgenders[k] for k in range(K)}
    tracker.cluster_names = dict(names)
    return tracker


def analyze_audio(audio, sr: int = SR, threshold: float | None = None,
                  max_speakers: int | None = None, target_speakers: int = 0,
                  profile_key: str = ""):
    audio = np.asarray(audio, dtype=np.float32).reshape(-1)
    if sr != SR:
        import librosa

        audio = librosa.resample(audio, orig_sr=sr, target_sr=SR).astype(np.float32)
    return _analyze_offline(audio, SR, threshold, max_speakers, target_speakers, profile_key)


def analyze_wav(wav_path: Path, threshold: float | None = None,
                max_speakers: int | None = None, target_speakers: int = 0,
                profile_key: str = ""):
    import soundfile as sf

    audio, sr = sf.read(str(wav_path), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1).astype(np.float32)
    return analyze_audio(audio, sr, threshold=threshold, max_speakers=max_speakers,
                         target_speakers=target_speakers, profile_key=profile_key)


def assign_to_utterances(session_id: int, tracker: SpeakerTracker) -> int:
    """把声纹时间线的说话人编号挂到已有会话的每句转写上，并同步性别。"""
    if tracker is None or not tracker.times:
        return 0
    rows = store.list_utterances(session_id)
    labels = set()
    changed = 0
    with store.connect() as conn:
        for u in rows:
            spk = tracker.majority(u["t_start"], u["t_end"])
            if spk is None:
                continue
            conn.execute("UPDATE utterance SET speaker_id = ? WHERE id = ?", (spk, u["id"]))
            labels.add(int(spk))
            changed += 1
        for lab in labels:
            conn.execute(
                "INSERT OR IGNORE INTO speaker (session_id, label) VALUES (?, ?)",
                (session_id, lab),
            )
            g = tracker.gender_of(lab)
            if g:
                conn.execute(
                    "UPDATE speaker SET gender = ? WHERE session_id = ? AND label = ?",
                    (g, session_id, lab),
                )
            name = tracker.name_of(lab)
            if name:
                conn.execute(
                    "UPDATE speaker SET name = ? WHERE session_id = ? AND label = ? "
                    "AND (name IS NULL OR name = '')",
                    (name, session_id, lab),
                )
        if labels:
            keep = ",".join("?" for _ in labels)
            conn.execute(
                f"DELETE FROM speaker WHERE session_id = ? AND label NOT IN ({keep})",
                [session_id, *labels],
            )
    return changed
