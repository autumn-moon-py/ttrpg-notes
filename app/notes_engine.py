"""每 120 秒把新增转写并入笔记文档。

笔记是一份持续维护的 Markdown 文档，按章节组织。模型只看
"当前文档 + 新增转写"，输出这一段里的新增条目；合并由程序完成，
避免模型重写整章时丢掉前文。用户手动改过的章节会被锁定，模型不再改动。
"""

import difflib
import json
import math
import re
import threading

from . import llm, store

KINDS = {"plot", "clue", "npc", "place", "item", "todo"}

# 只保留客观的机制数值，其余取舍交给提示词规范
JUNK = re.compile(r"(HP|MP|生命值|理智值|检定|伤害|闪避|命中|回合|第\d+轮|掉血)")
# 提示词禁用的程度副词，落库前再清一遍
ADVERBS = re.compile(r"(微微|稍微|稍稍|略微|非常|十分)")


def is_junk(text: str) -> bool:
    return bool(JUNK.search(text))


def tidy(text: str) -> str:
    return ADVERBS.sub("", text).strip()

SYSTEM = """你是跑团记录员。你会看到一份已有的笔记文档和一段新的实况转写。
你只负责提取这一段里的新增信息，不要复述文档里已有的内容。

只输出 json，不要任何解释。格式示例：
{"sections":[{"key":"clue","content":"- 委托人两天前离家未归\\n- 地下室有腐臭异味"}]}

key 只能是这六个之一：
plot 剧情进展 / clue 线索 / npc 人物 / place 地点 / item 物品 / todo 待办

写法要求：
- 每条以 "- " 开头，一条一行，一句话讲完，不超过 25 字
- 只写事实：谁做了什么、发现了什么、决定了什么、得到了什么
- 只写新增；与文档中已有条目重复或意思相同的，不要输出
- 每个章节本次最多输出 3 条，只挑最重要的
- 按重要性取舍：优先情报、线索、人物与地点，日常动作不写
- 不写外貌、表情、情绪、氛围、环境描写
- 不用“你们”“我们”；单人行动写角色名（KP、小玉、山雀铃、幻望），多人共同行动才写“众人”
- 同一事实只写进最合适的章节
- plot 只记推进剧情的节点：接受委托、关键决定、地点转移、遭遇与结果、重大伤亡、结局；不记开门、坐下、翻找这类动作
- 战斗整场压缩成一两条：交战对象、结果、重要伤亡；不记单次攻击、命中判定、HP/MP 变化、理智检定、回合过程
- 谜题、暗号、问题的答案与关键问答放 clue
- clue 只记可复用的情报：异常事实、矛盾、指向真相或下一步的信息；不记行动过程、对话往来、操作步骤、判定，也不记常识性背景（产品功能、机构流程、礼仪客套）
- clue 把指向同一件事的条目合并成一条，一条只讲一条情报链
- place 只记有信息量的地点与特征；无特点、无异常的形容不写
- item 记可携带、可获取的实物（手机、信件、工具、药物）；环境中的现象、气味、痕迹放 clue

禁止：
- 推测、补充设定、“可能”“似乎”“众人推测”
- “微微”“稍微”“非常”“十分”这类修饰词

没有新增信息就输出 {"sections":[]}"""


def _bullets(text: str):
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("-"):
            line = line.lstrip("-").strip()
        if line:
            out.append(line)
    return out


def _key(text: str) -> str:
    return re.sub(r"[\s，。、；：,.;:!?？！“”\"'（）()【】\[\]]", "", text)


def _similar(a: str, b: str) -> bool:
    ka, kb = _key(a), _key(b)
    if not ka or not kb:
        return False
    if ka == kb:
        return True
    short, long = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
    if len(short) >= 6 and short in long:
        return True
    return difflib.SequenceMatcher(None, ka, kb).ratio() >= 0.72


def merge_bullets(old_text: str, incoming: str) -> str:
    """把新增条目并入原有条目，重复的不再追加。"""
    kept = _bullets(old_text)
    for item in _bullets(incoming):
        item = tidy(item)
        if len(item) < 2 or is_junk(item):
            continue
        if any(_similar(item, k) for k in kept):
            continue
        kept.append(item)
    return "\n".join(f"- {b}" for b in kept)


# 各章上限按本场时长动态计算，短团条目少、长团条目多，但不是线性膨胀
def limits_for(minutes: float) -> dict:
    base = round(2.1 * math.sqrt(max(minutes, 10.0)))
    base = max(12, min(base, 60))
    return {
        "plot": base,
        "clue": base,
        "npc": max(6, round(base * 0.5)),
        "place": max(6, round(base * 0.5)),
        "item": max(4, min(12, round(base * 0.35))),
        "todo": max(4, min(8, round(base * 0.35))),
    }

CONSOLIDATE_SYSTEM = """你在整理跑团笔记的「__TITLE__」章。输入是本章现有全部条目，按发生顺序排列。

__SPEC__

只输出 json，不要解释：
{"content":"- 要点一\\n- 要点二"}

要求：
- 每条以 "- " 开头，一行一条，一条只讲一个事实链，不超过 35 字
- 输出条数不超过 __LIMIT__ 条
- 不要只保留前段，记录越靠后往往越关键
- 专有名词保持原样
- 单人行动保留角色名，不要改成“众人”"""

# 各章「什么该留、什么该删」的通用规范，与具体模组无关
SPECS = {
    "plot": """只保留推进剧情的节点：接受委托、关键决定、地点转移、遭遇与结果、重大伤亡、结局。
删掉日常动作、单次攻击、判定、重复的决定、铺垫与闲聊。""",
    "clue": """只保留可复用的情报：异常事实、矛盾、指向真相或下一步的信息。
优先记录机制、动机、手段、代价、受害者与结局；产品评价、界面功能、注册流程、问话流程靠后或删掉。
删掉行动过程、对话往来、操作步骤、判定、常识性背景与重复描述。
把指向同一件事的条目合并成一条，一条只讲一条情报链。""",
    "npc": "只保留对调查有用的人物信息：身份、关系、动机、立场、去向。同一人物合并成一条。",
    "place": "只保留有信息量的地点：位置、用途、异常特征。同类合并。",
    "item": "只保留可携带、可获取的实物及其用途。",
    "todo": "只保留仍未完成的待办，已完成或过时的删掉。",
}


def _rewrite(key: str, title: str, content: str, limit: int) -> str:
    user = f"现有条目：\n{content}"
    system = (
        CONSOLIDATE_SYSTEM.replace("__TITLE__", title)
        .replace("__SPEC__", SPECS.get(key, ""))
        .replace("__LIMIT__", str(limit))
    )
    try:
        raw = llm.chat(system, user, timeout=120, model=llm.SUMMARY_MODEL)
    except Exception as exc:
        print(f"[consolidate {title}] 失败：{exc}", flush=True)
        return ""
    body = str(_extract_json(raw).get("content", "")).strip()
    return "\n".join(f"- {b}" for b in _bullets(body))


def _consolidate(key: str, title: str, content: str, limit: int, depth: int = 0) -> str:
    """按章节规范重写；整段压不下来就按时间切半分别压，保证结尾不被丢。"""
    bullets = _bullets(content)
    if len(bullets) <= limit:
        return content if content.strip() else ""

    body = _rewrite(key, title, content, limit)
    lines = _bullets(body)
    if lines and len(lines) <= max(limit + 4, int(limit * 1.4)):
        return body

    if depth >= 2:
        return body or content

    # 模型没压下来：按时间切两半，各自压到一半额度
    mid = len(bullets) // 2
    quota = max(4, limit // 2)
    head = _consolidate(
        key, title, "\n".join(f"- {b}" for b in bullets[:mid]), quota, depth + 1
    )
    tail = _consolidate(
        key, title, "\n".join(f"- {b}" for b in bullets[mid:]), quota, depth + 1
    )
    merged = "\n".join(x for x in (head, tail) if x)
    # 两半之间可能又出现重复主题，合并后再去重一次
    kept = []
    for b in _bullets(merged):
        if any(_similar(b, k) for k in kept):
            continue
        kept.append(b)
    result = "\n".join(f"- {b}" for b in kept)
    return result or body or content


TODO_SYSTEM = """你在整理跑团笔记的待办。你会看到本次的剧情进展和现有待办，请删掉已经完成或已经过时的待办。

只输出 json，不要解释：
{"content":"- 待办一\\n- 待办二"}

要求：
- 只从现有待办中挑选保留，不要新增条目
- 每条以 "- " 开头，不超过 25 字
- 没有剩余待办就输出 {"content":""}"""


def _prune_todo(plot_text: str, todo_text: str, limit: int):
    """结合剧情进展清理待办，去掉已完成的；失败返回 None，空串表示全部清空。"""
    user = (
        "剧情进展：\n"
        + (plot_text.strip() or "（空）")
        + "\n\n现有待办：\n"
        + (todo_text.strip() or "（空）")
        + f"\n\n最多保留 {limit} 条。"
    )
    try:
        raw = llm.chat(TODO_SYSTEM, user, timeout=60, model=llm.SUMMARY_MODEL)
    except Exception as exc:
        print(f"[prune todo] 失败：{exc}", flush=True)
        return None
    data = _extract_json(raw)
    body = str(data.get("content", "")).strip()
    if not body:
        return ""
    return "\n".join(f"- {b}" for b in _bullets(body)[:limit])


def _extract_json(raw: str) -> dict:
    if not raw:
        return {}
    start = raw.find("{")
    if start == -1:
        return {}
    end = raw.rfind("}")
    if end > start:
        try:
            return json.loads(raw[start:end + 1])
        except json.JSONDecodeError:
            pass
    frag = raw[start:]
    for suffix in ("]}", "]", "}"):
        try:
            return json.loads(frag + suffix)
        except json.JSONDecodeError:
            continue
    return {}


WINDOW_SECONDS = 120
_rebuild_lock = threading.Lock()


def window_start_for(session_id: int, t: float, rows=None) -> float:
    """把时间点归到所属窗口起点；窗口统一按 120 秒整数倍对齐。"""
    return float(int(t // WINDOW_SECONDS) * WINDOW_SECONDS)


def rebuild_windows(session_id: int, window_starts) -> int:
    """重算指定窗口，用于加词后只回溯受影响的片段。"""
    starts = sorted(set(window_starts))
    with _rebuild_lock:
        store.ensure_sections(session_id)
        rows = store.list_utterances(session_id)
        done = 0
        for w in starts:
            batch = [u for u in rows if w <= u["t_start"] < w + WINDOW_SECONDS]
            store.clear_window(session_id, w)
            if not batch:
                continue
            process_window(session_id, batch, w, w + WINDOW_SECONDS)
            done += 1
        print(f"[rebuild] 会话 {session_id} 重算 {done}/{len(starts)} 个窗口", flush=True)
    return done


def process_window(session_id: int, batch, t0: float, t1: float, mark: bool = True):
    """处理一个时间窗。返回更新的章节 key 列表；None 表示失败且未标记窗口。

    mark=False 用于实时链路的“中场补写”：先出内容但不标记完成，
    等窗口真正结束后会再跑一次，靠去重避免重复条目。
    """
    if not batch or not llm.available():
        return []
    if store.window_done(session_id, t0):
        return []

    store.ensure_sections(session_id)
    limits = limits_for(store.session_minutes(session_id))
    sections = store.list_sections(session_id)
    by_key = {s["key"]: s for s in sections}

    doc_lines = []
    for s in sections:
        body = s["content"].strip() or "（空）"
        doc_lines.append(f"## {s['title']}\n{body}")

    names = store.speaker_names(session_id)

    def who(u):
        sid = u.get("speaker_id")
        if sid is None:
            return ""
        label = names.get(sid) or ""
        return f"{label}：" if label else ""

    lines = []
    for u in batch:
        rel = int(max(0, u["t_start"] - t0))
        lines.append(f"[{rel}] {who(u)}{u['final_text']}")

    user = (
        "当前文档：\n\n"
        + "\n\n".join(doc_lines)
        + f"\n\n新增转写（第 {int(t0)} 到 {int(t1)} 秒）：\n"
        + "\n".join(lines)
    )

    try:
        started = __import__("time").time()
        raw = llm.chat(SYSTEM, user)
    except Exception as exc:
        print(f"[window {int(t0)}] 失败：{exc}", flush=True)
        return None

    data = _extract_json(raw)
    if not isinstance(data.get("sections"), list):
        return None

    updated = []
    for item in data["sections"]:
        key = str(item.get("key", "")).strip()
        content = str(item.get("content", "")).strip()
        if key not in KINDS or not content:
            continue
        sec = by_key.get(key)
        if sec and sec["locked"]:
            # 用户改过并锁定的章节，模型不许覆盖
            continue
        merged = merge_bullets(sec["content"] if sec else "", content)
        limit = limits.get(key, 20)
        # 攒到两倍上限再按主题合并，减少反复改写
        if len(_bullets(merged)) > limit * 2:
            title = sec["title"] if sec else key
            merged = _consolidate(key, title, merged, limit) or merged
        store.update_section(session_id, key, merged)
        updated.append(key)

    if mark:
        store.mark_window(session_id, t0)
    print(
        f"[window {int(t0)}] {round(__import__('time').time() - started, 1)}s updated={updated}",
        flush=True,
    )
    return updated
