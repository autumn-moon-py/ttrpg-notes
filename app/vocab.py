"""术语词表：加载、定点纠正、同音误识扫描。

词表职责分三层：
- variants 等价合法写法，只用于识别"这句里有领域词"，不做替换
- fixes    确认过的误识，直接替换
- scan     用同音匹配自动发现"可能是某个术语被听错"的片段，产出待确认候选
"""

import json
from collections import Counter
from functools import lru_cache

from pypinyin import lazy_pinyin

from . import config

TERMS_DIR = config.DATA / "terms"

# 当前会话的词表作用域：通用包始终加载，规则包与模组包按会话绑定
_ctx = {"session_id": None, "rulebook": "coc7", "module": ""}


def set_context(session_id=None, rulebook: str = "coc7", module: str = ""):
    _ctx["session_id"] = session_id
    _ctx["rulebook"] = rulebook or "coc7"
    _ctx["module"] = module or ""
    reload_terms()


def _belongs(data: dict, stem: str) -> bool:
    scope = data.get("scope", "general")
    if scope == "general":
        return True
    if scope == "rulebook":
        return stem == _ctx["rulebook"] or data.get("rulebook") == _ctx["rulebook"]
    if scope == "module":
        return stem == _ctx["module"]
    if scope == "session":
        return _ctx["session_id"] is not None and stem == f"session_{_ctx['session_id']}"
    return False

# 权重按"错了之后能不能补救"定，而不是按领域重要性。
# 规则词错了模型能从上下文猜回，专名错了会把整场笔记串错。
WEIGHT_BY_KIND = {
    "person": 100,
    "place": 95,
    "clue": 90,
    "org": 85,
    "item": 75,
    "event": 70,
    "role": 50,
    "lore": 45,
    "tool": 40,
    "derived": 35,
    "skill": 30,
    "mechanic": 25,
    "meta": 25,
    "attribute": 20,
}


def term_weight(t) -> int:
    if "weight" in t:
        return int(t["weight"])
    return WEIGHT_BY_KIND.get(t.get("kind", ""), 20)


def weight_band(w: int) -> str:
    if w >= 90:
        return "P0"
    if w >= 70:
        return "P1"
    if w >= 45:
        return "P2"
    return "P3"


def term_files():
    """词表按包拆分：通用、规则系统、模组各一个文件，可随时增删。"""
    return sorted(TERMS_DIR.glob("*.json"))


@lru_cache(maxsize=1)
def load_terms():
    terms = []
    for f in term_files():
        data = json.loads(f.read_text(encoding="utf-8"))
        if not _belongs(data, f.stem):
            continue
        scope = data.get("scope", "general")
        for t in data.get("terms", []):
            item = dict(t)
            item.setdefault("scope", scope)
            item["source"] = f.stem
            terms.append(item)
    return terms


@lru_cache(maxsize=8192)
def _py(s: str) -> str:
    return "".join(lazy_pinyin(s))


def pinyin(s: str) -> str:
    return _py(s)


def reload_terms():
    """新增词表包后必须清缓存，否则新增的词不会生效。"""
    load_terms.cache_clear()
    _index.cache_clear()
    _fix_map.cache_clear()
    _asr_cache.cache_clear()


@lru_cache(maxsize=1)
def _asr_cache():
    """专名类写法按权重排好序，供 ASR 热词/上下文使用；增删词后随 reload_terms 失效。"""
    terms = sorted(load_terms(), key=term_weight, reverse=True)
    out, seen = [], set()
    for t in terms:
        for form in [t["canonical"], *t.get("variants", [])]:
            form = form.strip()
            if len(form) < 2 or form in seen:
                continue
            seen.add(form)
            out.append(form)
    return out


def asr_hotwords(limit: int = 80) -> list[str]:
    return _asr_cache()[:limit]


def asr_context(limit: int = 80) -> str:
    """给支持系统提示的 ASR 模型提供专名上下文。"""
    words = asr_hotwords(limit)
    if not words:
        return ""
    return "以下是本场跑团中可能出现的专有名词，转写时请保持这些写法：" + "、".join(words)


def _has_ascii(s: str) -> bool:
    return any(ord(c) < 128 for c in s)


@lru_cache(maxsize=1)
def _index():
    """按字长分组：{长度: [(拼音, canonical, 合法写法集合, 实际匹配写法, 权重)]}"""
    by_len = {}
    for t in load_terms():
        forms = {t["canonical"], *t.get("variants", [])}
        w = term_weight(t)
        for f in forms:
            if len(f) < 2 or _has_ascii(f):
                continue
            by_len.setdefault(len(f), []).append((_py(f), t["canonical"], forms, f, w))
    return by_len


@lru_cache(maxsize=1)
def _fix_map():
    pairs = {}
    for t in load_terms():
        for bad in t.get("fixes", []):
            if bad and bad not in pairs:
                pairs[bad] = t["canonical"]
    # 长词优先，避免「高原玛丽」先被「玛丽」替换成「高原高原麻理」
    return dict(sorted(pairs.items(), key=lambda kv: -len(kv[0])))


def apply_fixes(text: str) -> str:
    for bad, good in _fix_map().items():
        if bad in text:
            text = text.replace(bad, good)
    return text


def is_known_word(w: str) -> bool:
    for entry in _index().get(len(w), []):
        if w in entry[2]:
            return True
    return False


def scan_suspects(text: str, min_weight: int = 0):
    """返回 [(原文片段, 建议术语, 拼音, 置信档, 权重)]。

    2 字词同音误报率高（体质/体制、意志/一致），单独标为 low；
    3 字以上同音词稀少，标为 high。
    min_weight 用于只关注专名类高权重词。
    """
    hits = []
    idx = _index()
    n = len(text)
    for length, entries in idx.items():
        if n < length:
            continue
        level = "high" if length >= 3 else "low"
        for i in range(0, n - length + 1):
            win = text[i:i + length]
            if _has_ascii(win):
                continue
            p = _py(win)
            for pinyin, canonical, forms, matched, weight in entries:
                if weight < min_weight:
                    continue
                if p == pinyin and win not in forms:
                    hits.append((win, matched, pinyin, level, weight))
    seen = set()
    out = []
    for h in hits:
        key = (h[0], h[1])
        if key in seen:
            continue
        seen.add(key)
        out.append(h)
    return out


# 专名一般不含这些虚词/高频字，用来压掉跨词边界拼出来的噪声
STOP_CHARS = set("的了是在个这那我你他她它们和就也都很不有要会着过把被让给对从向于为与及而且但所以如果什么怎么可以没")


def scan_variants(texts, min_len: int = 2, max_len: int = 5, min_total: int = 2):
    """找出同一拼音对应多种汉字写法的片段组。

    ASR 把专名听错时，同一个词常被写成几种不同的字，但拼音一致。
    这比对着预置词表匹配更能发现"还没进词表的专名"。
    返回 [(拼音, [(写法, 次数)...])]，按总出现次数降序。
    """
    groups: dict[str, Counter] = {}
    for t in texts:
        n = len(t)
        for length in range(min_len, max_len + 1):
            if n < length:
                break
            for i in range(n - length + 1):
                win = t[i:i + length]
                if len(win) < length or _has_ascii(win):
                    continue
                if any(ch in STOP_CHARS for ch in win):
                    continue
                p = _py(win)
                if len(p) < 5:
                    continue
                groups.setdefault(p, Counter())[win] += 1

    out = []
    for p, c in groups.items():
        if len(c) < 2:
            continue
        if sum(c.values()) < min_total:
            continue
        # 至少一个写法出现 2 次以上，才值得看
        if max(c.values()) < 2:
            continue
        out.append((p, c.most_common()))
    out.sort(key=lambda x: -sum(v for _, v in x[1]))
    return out


if __name__ == "__main__":
    samples = [
        "我觉得应该做一个零听检定",
        "你先侦察一下那个房间",
        "这个克苏鲁深化有点高",
        "把散值扣一下",
        "用图书馆使用查一查",
        "这个村规里给个奖励色",
    ]
    print(f"词表文件：{[f.name for f in term_files()]}")
    print(f"词表条目：{len(load_terms())}")
    for s in samples:
        print(f"{s}\n  fixes -> {apply_fixes(s)}\n  suspects -> {scan_suspects(s)}")
