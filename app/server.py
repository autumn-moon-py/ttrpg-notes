"""本地 Web 服务：三栏笔记界面、转写回放、笔记与词表 API、定时整理。"""

import asyncio
import json
import threading
import time
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from . import config, llm, notes_engine, session_terms, store, vocab

WINDOW_SECONDS = notes_engine.WINDOW_SECONDS


class NoteIn(BaseModel):
    text: str
    block_type: str = "memo"
    t_anchor: Optional[float] = None
    ref_utt_id: Optional[int] = None


class NotePatch(BaseModel):
    text: Optional[str] = None
    status: Optional[str] = None


class UtterancePatch(BaseModel):
    text: str


class TermIn(BaseModel):
    canonical: str
    aliases: list[str] = []
    kind: str = "person"


class SpeakerPatch(BaseModel):
    name: str


class DocPatch(BaseModel):
    content: str
    locked: Optional[bool] = None


class DocAppend(BaseModel):
    key: str = "plot"
    text: str


def create_app(session_id: int, speed: float = 1.0, live: bool = False) -> FastAPI:
    utterances = store.list_utterances(session_id)
    sess = store.get_session(session_id) or {}
    vocab.set_context(
        session_id, sess.get("rulebook_key", "coc7"), sess.get("module_key", "")
    )

    async def scheduler():
        """回放模式：按虚拟时钟推进，每 120 秒整理一次新增转写。

        已经处理过的窗口直接跳过，不占用等待时间，这样重启后能从断点继续。
        实时模式的窗口由 live.NotesWorker 处理，这里直接退出。
        """
        if live or not utterances or not llm.available():
            return
        last = utterances[-1]["t_start"]
        window_start = 0.0
        first_pending = True
        while window_start <= last:
            window_end = window_start + WINDOW_SECONDS
            if store.window_done(session_id, window_start):
                window_start = window_end
                continue

            batch = [
                u for u in utterances if window_start <= u["t_start"] < window_end
            ]
            if not batch:
                window_start = window_end
                continue

            if not first_pending:
                await asyncio.sleep(WINDOW_SECONDS / speed)
            first_pending = False

            await asyncio.to_thread(
                notes_engine.process_window, session_id, batch, window_start, window_end
            )
            window_start = window_end

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(scheduler())
        yield
        task.cancel()

    app = FastAPI(lifespan=lifespan)

    @app.get("/")
    def index():
        html = (config.ROOT / "app" / "web" / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(html)

    @app.get("/api/status")
    def get_status():
        count = len(store.list_utterances(session_id)) if live else len(utterances)
        return {
            "llm": llm.available(),
            "llm_desc": llm.describe(),
            "utterances": count,
            "window": WINDOW_SECONDS,
            "speed": speed,
            "live": live,
        }

    @app.get("/events")
    async def events():
        if live:
            async def gen_live():
                last_id = 0
                seen = {}
                while True:
                    rows = await asyncio.to_thread(store.list_utterances, session_id)
                    for item in rows:
                        sig = (item["final_text"], item["t_end"], item["speaker_id"])
                        if item["id"] > last_id:
                            last_id = item["id"]
                            seen[item["id"]] = sig
                            yield "data: " + json.dumps(item, ensure_ascii=False) + "\n\n"
                        elif seen.get(item["id"]) != sig:
                            seen[item["id"]] = sig
                            yield "event: update\ndata: " + json.dumps(item, ensure_ascii=False) + "\n\n"
                    await asyncio.sleep(1.0)

            return StreamingResponse(
                gen_live(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
            )

        async def gen():
            if not utterances:
                yield "event: empty\ndata: {}\n\n"
                return
            t0 = utterances[0]["t_start"]
            origin = time.monotonic()
            for item in utterances:
                delay = (item["t_start"] - t0) / speed - (time.monotonic() - origin)
                if delay > 0:
                    await asyncio.sleep(delay)
                yield "data: " + json.dumps(item, ensure_ascii=False) + "\n\n"
            yield "event: done\ndata: {}\n\n"

        return StreamingResponse(
            gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.get("/api/notes")
    def get_notes():
        return store.list_notes(session_id)

    @app.post("/api/notes")
    def create_note(body: NoteIn):
        if not body.text.strip():
            raise HTTPException(status_code=400, detail="内容不能为空")
        note_id = store.add_note(
            session_id,
            body.block_type,
            body.text.strip(),
            body.t_anchor,
            body.ref_utt_id,
            "user",
        )
        return {"id": note_id}

    @app.patch("/api/notes/{note_id}")
    def patch_note(note_id: int, body: NotePatch):
        store.update_note(
            note_id,
            body.text,
            body.status,
            True if body.text is not None else None,
        )
        return {"ok": True}

    @app.delete("/api/notes/{note_id}")
    def remove_note(note_id: int):
        store.delete_note(note_id)
        return {"ok": True}

    @app.get("/api/utterances")
    def get_utterances():
        return store.list_utterances(session_id)

    @app.patch("/api/utterances/{utt_id}")
    def patch_utterance(utt_id: int, body: UtterancePatch):
        if not body.text.strip():
            raise HTTPException(status_code=400, detail="内容不能为空")
        store.update_utterance_text(utt_id, body.text.strip())
        return {"ok": True}

    @app.get("/api/terms")
    def get_terms():
        return session_terms.load_session(session_id).get("terms", [])

    @app.get("/api/speakers")
    def get_speakers():
        return store.list_speakers(session_id)

    @app.get("/api/doc")
    def get_doc():
        store.ensure_sections(session_id)
        return store.list_sections(session_id)

    @app.patch("/api/doc/{key}")
    def patch_doc(key: str, body: DocPatch):
        store.update_section(session_id, key, body.content, lock=bool(body.locked))
        return {"ok": True}

    @app.post("/api/doc/append")
    def append_doc(body: DocAppend):
        sections = {s["key"]: s for s in store.list_sections(session_id)}
        sec = sections.get(body.key)
        if not sec:
            raise HTTPException(status_code=400, detail="未知章节")
        text = body.text.strip()
        if not text:
            raise HTTPException(status_code=400, detail="内容不能为空")
        cur = sec["content"].rstrip()
        line = f"- {text}" if body.key != "plot" else text
        new = f"{cur}\n{line}" if cur else line
        store.update_section(session_id, body.key, new)
        return {"ok": True}

    @app.patch("/api/speakers/{label}")
    def patch_speaker(label: int, body: SpeakerPatch):
        store.set_speaker_name(session_id, label, body.name.strip())
        return {"ok": True}

    @app.post("/api/terms")
    def create_term(body: TermIn):
        canonical = body.canonical.strip()
        if not canonical:
            raise HTTPException(status_code=400, detail="词不能为空")
        session_terms.upsert_term(session_id, canonical, body.aliases, body.kind)
        changed = session_terms.backfill(session_id, canonical, body.aliases)
        # 笔记里已有的错误写法同步纠正，避免回溯后新旧两份并存
        session_terms.backfill_notes(session_id, canonical, body.aliases)

        # 只重算受影响的窗口；跑完的会话也能增量刷新，不阻塞接口
        rows = store.list_utterances(session_id)
        starts = {
            notes_engine.window_start_for(session_id, c["t_start"], rows) for c in changed
        }
        if starts:
            threading.Thread(
                target=notes_engine.rebuild_windows,
                args=(session_id, starts),
                daemon=True,
            ).start()
        return {"ok": True, "changed": len(changed), "windows": len(starts)}

    return app
