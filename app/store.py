"""SQLite 存储：会话、转写、笔记。"""

import sqlite3
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS session (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    source_path TEXT NOT NULL,
    clip_key    TEXT NOT NULL,
    rulebook_key TEXT NOT NULL DEFAULT 'coc7',
    module_key   TEXT NOT NULL DEFAULT '',
    created_at  TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(source_path, clip_key)
);
CREATE TABLE IF NOT EXISTS utterance (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id   INTEGER NOT NULL,
    source_type  TEXT NOT NULL DEFAULT 'audio',
    speaker_id   INTEGER,
    t_start      REAL NOT NULL,
    t_end        REAL NOT NULL,
    raw_text     TEXT NOT NULL DEFAULT '',
    final_text   TEXT NOT NULL DEFAULT '',
    asr_conf     REAL,
    term_version INTEGER NOT NULL DEFAULT 0,
    locked       INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (session_id) REFERENCES session(id)
);
CREATE INDEX IF NOT EXISTS idx_utt_session_t ON utterance(session_id, t_start);
CREATE TABLE IF NOT EXISTS note (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    block_type TEXT NOT NULL DEFAULT 'memo',
    text       TEXT NOT NULL,
    t_anchor   REAL,
    ref_utt_id INTEGER,
    source     TEXT NOT NULL DEFAULT 'user',
    status     TEXT NOT NULL DEFAULT 'active',
    locked     INTEGER NOT NULL DEFAULT 0,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (session_id) REFERENCES session(id)
);
CREATE INDEX IF NOT EXISTS idx_note_session ON note(session_id, t_anchor);
CREATE TABLE IF NOT EXISTS processed_window (
    session_id   INTEGER NOT NULL,
    window_start REAL NOT NULL,
    created_at   TEXT DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (session_id, window_start)
);
CREATE TABLE IF NOT EXISTS speaker (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    label      INTEGER NOT NULL,
    name       TEXT NOT NULL DEFAULT '',
    gender     TEXT NOT NULL DEFAULT '',
    UNIQUE(session_id, label)
);
CREATE TABLE IF NOT EXISTS doc_section (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL,
    key        TEXT NOT NULL,
    title      TEXT NOT NULL,
    content    TEXT NOT NULL DEFAULT '',
    sort       INTEGER NOT NULL DEFAULT 0,
    locked     INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(session_id, key)
);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def _migrate_session_unique(conn):
    """旧版本把 source_path 设成唯一，导致同一视频换模型或换片段无法建新会话。"""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='session'"
    ).fetchone()
    if not row or "source_path TEXT NOT NULL UNIQUE" not in (row["sql"] or ""):
        return
    conn.execute("ALTER TABLE session RENAME TO session_legacy")
    conn.execute(
        """CREATE TABLE session (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT NOT NULL,
            source_path TEXT NOT NULL,
            clip_key    TEXT NOT NULL,
            rulebook_key TEXT NOT NULL DEFAULT 'coc7',
            module_key   TEXT NOT NULL DEFAULT '',
            created_at  TEXT DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(source_path, clip_key)
        )"""
    )
    conn.execute(
        """INSERT INTO session (id, title, source_path, clip_key, created_at)
           SELECT id, title, source_path, clip_key, created_at FROM session_legacy"""
    )
    conn.execute("DROP TABLE session_legacy")


def _migrate_session_scope(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(session)")]
    if "rulebook_key" not in cols:
        conn.execute("ALTER TABLE session ADD COLUMN rulebook_key TEXT NOT NULL DEFAULT 'coc7'")
    if "module_key" not in cols:
        conn.execute("ALTER TABLE session ADD COLUMN module_key TEXT NOT NULL DEFAULT ''")


def _migrate_speaker_gender(conn):
    cols = [r[1] for r in conn.execute("PRAGMA table_info(speaker)")]
    if cols and "gender" not in cols:
        conn.execute("ALTER TABLE speaker ADD COLUMN gender TEXT NOT NULL DEFAULT ''")


def _migrate_window_align(conn):
    """窗口起点统一成 120 秒整数倍，兼容早期以首句为基准的旧标记。"""
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= 2:
        return
    conn.execute(
        """CREATE TABLE processed_window_new (
               session_id   INTEGER NOT NULL,
               window_start REAL NOT NULL,
               created_at   TEXT DEFAULT CURRENT_TIMESTAMP,
               PRIMARY KEY (session_id, window_start)
           )"""
    )
    conn.execute(
        """INSERT OR IGNORE INTO processed_window_new (session_id, window_start, created_at)
           SELECT session_id, CAST(window_start / 120 AS INTEGER) * 120, created_at
           FROM processed_window"""
    )
    conn.execute("DROP TABLE processed_window")
    conn.execute("ALTER TABLE processed_window_new RENAME TO processed_window")
    conn.execute("PRAGMA user_version = 2")


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)
        _migrate_session_unique(conn)
        _migrate_session_scope(conn)
        _migrate_speaker_gender(conn)
        cols = [r[1] for r in conn.execute("PRAGMA table_info(note)")]
        if cols and "ref_utt_id" not in cols:
            conn.execute("ALTER TABLE note ADD COLUMN ref_utt_id INTEGER")
        _migrate_window_align(conn)


def get_or_create_session(
    title: str,
    source_path: str,
    clip_key: str,
    rulebook_key: str = "coc7",
    module_key: str = "",
) -> int:
    with connect() as conn:
        row = conn.execute(
            "SELECT id FROM session WHERE source_path = ? AND clip_key = ?",
            (source_path, clip_key),
        ).fetchone()
        if row:
            conn.execute(
                "UPDATE session SET rulebook_key = ?, module_key = ? WHERE id = ?",
                (rulebook_key, module_key, row["id"]),
            )
            return row["id"]
        cur = conn.execute(
            """INSERT INTO session (title, source_path, clip_key, rulebook_key, module_key)
               VALUES (?, ?, ?, ?, ?)""",
            (title, source_path, clip_key, rulebook_key, module_key),
        )
        return cur.lastrowid


def get_session(session_id: int):
    with connect() as conn:
        row = conn.execute(
            "SELECT id, title, rulebook_key, module_key FROM session WHERE id = ?",
            (session_id,),
        ).fetchone()
    return dict(row) if row else None


def ensure_speaker(session_id: int, label: int):
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO speaker (session_id, label) VALUES (?, ?)",
            (session_id, label),
        )


def replace_utterances(session_id: int, items):
    """整段替换转写；新结果带说话人时直接采用，否则按时间重叠保留旧标记。"""
    items = list(items)
    with connect() as conn:
        old = conn.execute(
            """SELECT t_start, t_end, speaker_id FROM utterance
               WHERE session_id = ? AND speaker_id IS NOT NULL""",
            (session_id,),
        ).fetchall()
        conn.execute("DELETE FROM utterance WHERE session_id = ?", (session_id,))
        conn.executemany(
            """INSERT INTO utterance
               (session_id, t_start, t_end, raw_text, final_text, asr_conf, speaker_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    session_id,
                    i["t_start"],
                    i["t_end"],
                    i["text"],
                    i["text"],
                    i["asr_conf"],
                    i.get("speaker"),
                )
                for i in items
            ],
        )
        labels = {i.get("speaker") for i in items if i.get("speaker") is not None}
        for label in labels:
            conn.execute(
                "INSERT OR IGNORE INTO speaker (session_id, label) VALUES (?, ?)",
                (session_id, int(label)),
            )
        genders = {}
        for i in items:
            if i.get("speaker") is not None and i.get("speaker_gender"):
                genders[int(i["speaker"])] = i["speaker_gender"]
        for label, gender in genders.items():
            conn.execute(
                "UPDATE speaker SET gender = ? WHERE session_id = ? AND label = ?",
                (gender, session_id, label),
            )
        names = {}
        for i in items:
            if i.get("speaker") is not None and i.get("speaker_name"):
                names[int(i["speaker"])] = i["speaker_name"]
        for label, name in names.items():
            conn.execute(
                "UPDATE speaker SET name = ? WHERE session_id = ? AND label = ? "
                "AND (name IS NULL OR name = '')",
                (name, session_id, label),
            )
        if not old or labels:
            return
        # 新旧句子按最大重叠时长匹配，重叠超过新句一半才认领
        for row in conn.execute(
            "SELECT id, t_start, t_end FROM utterance WHERE session_id = ?",
            (session_id,),
        ).fetchall():
            best_id, best_overlap = None, 0.0
            for o in old:
                overlap = min(row["t_end"], o["t_end"]) - max(row["t_start"], o["t_start"])
                if overlap > best_overlap:
                    best_overlap, best_id = overlap, o["speaker_id"]
            if best_id is not None and best_overlap > 0.5 * (row["t_end"] - row["t_start"]):
                conn.execute(
                    "UPDATE utterance SET speaker_id = ? WHERE id = ?",
                    (best_id, row["id"]),
                )


def insert_utterance(
    session_id: int,
    t_start: float,
    t_end: float,
    text: str,
    asr_conf: float = 0.0,
    speaker_id: int | None = None,
):
    """实时链路逐句入库，返回新 id。"""
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO utterance
               (session_id, t_start, t_end, raw_text, final_text, asr_conf, speaker_id)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (session_id, t_start, t_end, text, text, asr_conf, speaker_id),
        )
        if speaker_id is not None:
            conn.execute(
                "INSERT OR IGNORE INTO speaker (session_id, label) VALUES (?, ?)",
                (session_id, int(speaker_id)),
            )
        return cur.lastrowid


def extend_utterance(utt_id: int, text: str, t_end: float):
    """实时续句：把同一说话人的后续文本并到上一句末尾。"""
    with connect() as conn:
        conn.execute(
            """UPDATE utterance
               SET raw_text = raw_text || ?, final_text = final_text || ?, t_end = ?
               WHERE id = ?""",
            (text, text, t_end, utt_id),
        )


def list_utterances(session_id: int):
    with connect() as conn:
        rows = conn.execute(
            """SELECT u.id, u.t_start, u.t_end, u.final_text, u.asr_conf,
                      u.term_version, u.locked, u.speaker_id,
                      COALESCE(s.name, '') AS speaker_name
               FROM utterance u
               LEFT JOIN speaker s
                 ON s.session_id = u.session_id AND s.label = u.speaker_id
               WHERE u.session_id = ? ORDER BY u.t_start""",
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def count_utterances(session_id: int) -> int:
    with connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM utterance WHERE session_id = ?", (session_id,)
        ).fetchone()
    return row["n"]


def session_minutes(session_id: int) -> float:
    """本场时长（分钟），用于按长度动态决定各章条目上限。"""
    with connect() as conn:
        row = conn.execute(
            "SELECT MIN(t_start) AS a, MAX(t_end) AS b FROM utterance WHERE session_id = ?",
            (session_id,),
        ).fetchone()
    if not row or row["a"] is None or row["b"] is None:
        return 0.0
    return max(0.0, (row["b"] - row["a"]) / 60.0)


def update_utterance_text(utt_id: int, text: str, lock: bool = True):
    """lock=True 表示人工纠正，之后回溯不再改动它；批量回刷时传 False。"""
    with connect() as conn:
        if lock:
            conn.execute(
                "UPDATE utterance SET final_text = ?, locked = 1 WHERE id = ?", (text, utt_id)
            )
        else:
            conn.execute(
                "UPDATE utterance SET final_text = ? WHERE id = ?", (text, utt_id)
            )


def list_notes(session_id: int):
    with connect() as conn:
        rows = conn.execute(
            """SELECT id, block_type, text, t_anchor, ref_utt_id, source, status, locked, created_at
               FROM note WHERE session_id = ? ORDER BY t_anchor, id""",
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def add_note(
    session_id: int,
    block_type: str,
    text: str,
    t_anchor=None,
    ref_utt_id=None,
    source: str = "user",
    status: str = "active",
):
    with connect() as conn:
        cur = conn.execute(
            """INSERT INTO note (session_id, block_type, text, t_anchor, ref_utt_id, source, status)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (session_id, block_type, text, t_anchor, ref_utt_id, source, status),
        )
        return cur.lastrowid


def update_note(note_id: int, text=None, status=None, locked=None):
    fields = []
    values = []
    if text is not None:
        fields.append("text = ?")
        values.append(text)
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if locked is not None:
        fields.append("locked = ?")
        values.append(1 if locked else 0)
    if not fields:
        return
    values.append(note_id)
    with connect() as conn:
        conn.execute(f"UPDATE note SET {', '.join(fields)} WHERE id = ?", values)


def delete_note(note_id: int):
    with connect() as conn:
        conn.execute("DELETE FROM note WHERE id = ?", (note_id,))


def window_done(session_id: int, window_start: float) -> bool:
    with connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM processed_window WHERE session_id = ? AND window_start = ?",
            (session_id, window_start),
        ).fetchone()
    return row is not None


def list_speakers(session_id: int):
    with connect() as conn:
        rows = conn.execute(
            """SELECT label, name, gender FROM speaker WHERE session_id = ? ORDER BY label""",
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def set_speaker_name(session_id: int, label: int, name: str):
    with connect() as conn:
        conn.execute(
            """INSERT INTO speaker (session_id, label, name) VALUES (?, ?, ?)
               ON CONFLICT(session_id, label) DO UPDATE SET name = excluded.name""",
            (session_id, label, name),
        )


def set_speaker_name_if_empty(session_id: int, label: int, name: str):
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO speaker (session_id, label) VALUES (?, ?)",
            (session_id, label),
        )
        conn.execute(
            """UPDATE speaker SET name = ?
               WHERE session_id = ? AND label = ? AND (name IS NULL OR name = '')""",
            (name, session_id, label),
        )


def set_speaker_gender(session_id: int, label: int, gender: str):
    with connect() as conn:
        conn.execute(
            """INSERT INTO speaker (session_id, label, gender) VALUES (?, ?, ?)
               ON CONFLICT(session_id, label) DO UPDATE SET gender = excluded.gender""",
            (session_id, label, gender),
        )


def speaker_names(session_id: int) -> dict:
    return {s["label"]: s["name"] for s in list_speakers(session_id)}


SECTION_DEFS = [
    ("plot", "剧情进展", 10),
    ("clue", "线索", 20),
    ("npc", "人物", 30),
    ("place", "地点", 40),
    ("item", "物品", 50),
    ("todo", "待办", 60),
]


def ensure_sections(session_id: int):
    with connect() as conn:
        for key, title, sort in SECTION_DEFS:
            conn.execute(
                """INSERT OR IGNORE INTO doc_section (session_id, key, title, sort)
                   VALUES (?, ?, ?, ?)""",
                (session_id, key, title, sort),
            )


def list_sections(session_id: int):
    with connect() as conn:
        rows = conn.execute(
            """SELECT key, title, content, sort, locked, updated_at
               FROM doc_section WHERE session_id = ? ORDER BY sort""",
            (session_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def update_section(session_id: int, key: str, content: str, lock: bool = False):
    with connect() as conn:
        if lock:
            conn.execute(
                """UPDATE doc_section SET content = ?, locked = 1, updated_at = CURRENT_TIMESTAMP
                   WHERE session_id = ? AND key = ?""",
                (content, session_id, key),
            )
        else:
            conn.execute(
                """UPDATE doc_section SET content = ?, updated_at = CURRENT_TIMESTAMP
                   WHERE session_id = ? AND key = ?""",
                (content, session_id, key),
            )


def set_section_locked(session_id: int, key: str, locked: bool):
    with connect() as conn:
        conn.execute(
            "UPDATE doc_section SET locked = ? WHERE session_id = ? AND key = ?",
            (1 if locked else 0, session_id, key),
        )


def mark_window(session_id: int, window_start: float):
    with connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO processed_window (session_id, window_start) VALUES (?, ?)",
            (session_id, window_start),
        )


def clear_window(session_id: int, window_start: float):
    """取消某个窗口的完成标记，让它能被重新处理。"""
    with connect() as conn:
        conn.execute(
            "DELETE FROM processed_window WHERE session_id = ? AND window_start = ?",
            (session_id, window_start),
        )
