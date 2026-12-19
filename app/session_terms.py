"""会话级词表：运行时加词，并把历史转写里的同音错写法批量纠正。"""

import json

from . import config, store, vocab


def term_path(session_id: int):
    return config.DATA / "terms" / f"session_{session_id}.json"


def load_session(session_id: int):
    p = term_path(session_id)
    if not p.exists():
        return {"name": f"会话 {session_id}", "scope": "session", "terms": []}
    return json.loads(p.read_text(encoding="utf-8"))


def save_session(session_id: int, data):
    term_path(session_id).write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def upsert_term(session_id: int, canonical: str, aliases=None, kind: str = "person", weight=None):
    data = load_session(session_id)
    aliases = [a for a in (aliases or []) if a]
    terms = data.setdefault("terms", [])
    for t in terms:
        if t["canonical"] == canonical:
            t["fixes"] = sorted(set(t.get("fixes", [])) | set(aliases))
            if weight is not None:
                t["weight"] = weight
            break
    else:
        entry = {"canonical": canonical, "variants": [], "fixes": list(aliases), "kind": kind}
        if weight is not None:
            entry["weight"] = weight
        terms.append(entry)
    save_session(session_id, data)
    vocab.reload_terms()
    return data


def _ascii(s: str) -> bool:
    return any(ord(c) < 128 for c in s)


def _replace(text: str, target_py: set, lengths: list, forms: set, canonical: str) -> str:
    out = []
    i = 0
    n = len(text)
    while i < n:
        matched = False
        for length in lengths:
            if i + length > n:
                continue
            win = text[i:i + length]
            if _ascii(win):
                continue
            if win in forms:
                out.append(win)
                i += length
                matched = True
                break
            if vocab.pinyin(win) not in target_py:
                continue
            # 短词容易误伤常用词，只在它不是任何已知术语写法时才替换
            if length == 2 and vocab.is_known_word(win):
                continue
            out.append(canonical)
            i += length
            matched = True
            break
        if not matched:
            out.append(text[i])
            i += 1
    return "".join(out)


def backfill(session_id: int, canonical: str, aliases=None):
    """把历史转写里与 canonical 同音的其他写法替换成 canonical。返回改动列表。

    aliases 语义是"要替换掉的误识写法"，因此只有 canonical 本身算合法，不做替换。
    """
    aliases = [a for a in (aliases or []) if a]
    forms = {canonical}
    target_py = {vocab.pinyin(f) for f in {canonical, *aliases} if not _ascii(f)}
    lengths = sorted({len(f) for f in {canonical, *aliases} if not _ascii(f)}, reverse=True)
    if not target_py or not lengths:
        return []

    changed = []
    for r in store.list_utterances(session_id):
        if r["locked"]:
            continue
        text = r["final_text"]
        new = _replace(text, target_py, lengths, forms, canonical)
        if new != text:
            store.update_utterance_text(r["id"], new)
            changed.append(
                {"id": r["id"], "t_start": r["t_start"], "before": text, "after": new}
            )
    return changed


def backfill_notes(session_id: int, canonical: str, aliases=None) -> int:
    """把已生成笔记里的同音错写法一并纠正，避免回溯后新旧两份并存。"""
    aliases = [a for a in (aliases or []) if a]
    forms = {canonical}
    target_py = {vocab.pinyin(f) for f in {canonical, *aliases} if not _ascii(f)}
    lengths = sorted({len(f) for f in {canonical, *aliases} if not _ascii(f)}, reverse=True)
    if not target_py or not lengths:
        return 0

    changed = 0
    for s in store.list_sections(session_id):
        if s["locked"]:
            continue
        new = _replace(s["content"], target_py, lengths, forms, canonical)
        if new != s["content"]:
            store.update_section(session_id, s["key"], new)
            changed += 1
    return changed
