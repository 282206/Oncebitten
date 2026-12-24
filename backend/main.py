"""HTTP layer. Every visitor gets a private copy of the shop."""
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import agent, reviewer, tools
from .engine import Busy, Engine
from .world import ConflictError

DATA = Path(os.getenv("DATA_DIR", os.path.join(tempfile.gettempdir(), "oncebitten")))
PAUSE = float(os.getenv("REPLAY_PAUSE", "0.22"))
MAX_SESSIONS, SESSION_HOURS = 200, 12
MODEL_CALLS_PER_HOUR = int(os.getenv("MODEL_CALLS_PER_HOUR", "60"))  # protects the shared key

log = logging.getLogger("oncebitten")
app = FastAPI(title="OnceBitten")
_sessions, _lock, _model_calls = {}, threading.Lock(), deque()


def engine_for(sid, reset=False):
    if not re.fullmatch(r"[0-9a-f]{32}", sid or ""):
        raise HTTPException(400, "Missing or invalid session")
    with _lock:
        now = time.time()
        idle = sorted((seen, k) for k, (e, seen) in _sessions.items() if not e.running and k != sid)
        extra = len(_sessions) - MAX_SESSIONS + 1
        for i, (seen, k) in enumerate(idle):
            if now - seen > SESSION_HOURS * 3600 or i < extra:
                _sessions.pop(k)
                shutil.rmtree(DATA / k, ignore_errors=True)
        if reset and sid in _sessions:
            if _sessions[sid][0].running:
                raise Busy("The agent is still working")
            _sessions.pop(sid)
        if reset:
            shutil.rmtree(DATA / sid, ignore_errors=True)
        if sid not in _sessions:
            (DATA / sid).mkdir(parents=True, exist_ok=True)
            _sessions[sid] = [Engine(str(DATA / sid)), now]
        _sessions[sid][1] = now
        return _sessions[sid][0]


def spend_model_call():
    with _lock:
        now = time.time()
        while _model_calls and now - _model_calls[0] > 3600:
            _model_calls.popleft()
        if len(_model_calls) >= MODEL_CALLS_PER_HOUR:
            raise HTTPException(429, "The live agent has reached its hourly limit. Use one of the replays instead")
        _model_calls.append(now)


@app.exception_handler(tools.ToolError)
@app.exception_handler(ConflictError)
@app.exception_handler(Busy)
async def expected(_, e):
    return JSONResponse({"detail": str(e)}, 409)


class Run(BaseModel):
    replay: str | None = None
    goal: str = Field("", max_length=500)


class Steps(BaseModel):
    steps: list[int] = Field(max_length=500)


class Decision(BaseModel):
    approve: bool


class Edit(BaseModel):
    table: str
    id: str
    column: str
    value: str = Field(max_length=80)


class Toggle(BaseModel):
    enabled: bool


@app.post("/api/session")
def new_session():
    return {"session": uuid.uuid4().hex}


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/state")
def state(x_session: str = Header("")):
    return {**engine_for(x_session).state(), "live": agent.available(),
            "replays": {k: v[0] for k, v in agent.REPLAYS.items()}}


@app.post("/api/reset")
def reset(x_session: str = Header("")):
    engine_for(x_session, reset=True)
    return {"ok": True}


@app.post("/api/run")
def run(body: Run, x_session: str = Header("")):
    eng = engine_for(x_session)
    if body.replay:
        if body.replay not in agent.REPLAYS:
            raise HTTPException(400, "Unknown replay")
        goal, script = agent.REPLAYS[body.replay]
        work = lambda rid: script(eng, rid, lambda: time.sleep(PAUSE))
    else:
        goal = body.goal.strip()
        if not goal:
            raise HTTPException(400, "Type a task for the agent first")
        if not agent.available():
            raise HTTPException(400, "The live agent needs a GROQ_API_KEY on the server. Use one of the replays instead")
        spend_model_call()
        work = lambda rid: agent.run_live(eng, rid, goal)
    rid = eng.start_run(goal, "replay" if body.replay else "live")

    def job():
        try:
            eng.end_run(rid, "done", work(rid))
        except agent.ModelError as e:
            eng.end_run(rid, "failed", str(e))
        except Exception:
            log.exception("run failed")
            eng.end_run(rid, "failed", "The run stopped because of an unexpected error. Steps already taken can still be undone")

    threading.Thread(target=job, daemon=True).start()
    return {"run": rid}


@app.post("/api/run/{rid}/review")
def review(rid: str, x_session: str = Header("")):
    eng = engine_for(x_session)
    if rid not in eng.journal.runs:
        raise HTTPException(404, "No such run")
    if agent.available():
        spend_model_call()
    return reviewer.review(eng, rid)


@app.post("/api/undo/preview")
def preview(body: Steps, x_session: str = Header("")):
    return engine_for(x_session).preview(body.steps)


@app.post("/api/undo")
def undo(body: Steps, x_session: str = Header("")):
    eng = engine_for(x_session)
    done = eng.undo(body.steps)
    return {**done, "rule": eng.suggest_rule(done["id"])}


@app.post("/api/undo/{sid}/redo")
def redo(sid: int, x_session: str = Header("")):
    engine_for(x_session).redo(sid)
    return {"ok": True}


@app.post("/api/undo/{sid}/rule")
def add_rule(sid: int, x_session: str = Header("")):
    return {"rule": engine_for(x_session).add_rule(sid)}


@app.post("/api/rule/{rid}")
def toggle(rid: str, body: Toggle, x_session: str = Header("")):
    engine_for(x_session).toggle_rule(rid, body.enabled)
    return {"ok": True}


@app.post("/api/step/{sid}/decide")
def decide(sid: int, body: Decision, x_session: str = Header("")):
    engine_for(x_session).decide(sid, body.approve)
    return {"ok": True}


@app.post("/api/edit")
def edit(body: Edit, x_session: str = Header("")):
    engine_for(x_session).edit(body.table, body.id, body.column, body.value)
    return {"ok": True}


@app.get("/api/verify")
def verify(x_session: str = Header("")):
    eng = engine_for(x_session)
    with eng.lock:
        ok, count, bad = eng.journal.verify()
    return {"ok": ok, "events": count, "first_bad": bad}


app.mount("/", StaticFiles(directory=Path(__file__).parent.parent / "frontend", html=True))
