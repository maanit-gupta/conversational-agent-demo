"""FastAPI app: the page, the event stream, the turn API and the four mock endpoints.

Run:  uvicorn app.server:app     then open http://127.0.0.1:8000
"""

import asyncio
import json
import time
from typing import Annotated, Any, AsyncIterator, Literal

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from contextlib import asynccontextmanager

from app import actions, admin_repo, admin_routes, budget, config, db, desk, handoff, lang, pipeline, sarvam, selling, services, sessionlog, tracking, webhook_routes
from app import state as saved_state
from app.events import bus

import utils.transport
import utils.session
# Offline voice: no STT, so a recording stands for this phrase unless the page sends its own.
CANNED_TRANSCRIPT = "Book a cab to the airport"
MAX_AUDIO_BYTES = 3_000_000

PING_SECONDS = 15

@asynccontextmanager
async def _lifespan(_: FastAPI):
    db.init_db()
    admin_repo.run_migrations()
    admin_repo.seed_defaults()
    yield


app = FastAPI(title="Voice agent with live endpoint display", lifespan=_lifespan)
app.include_router(admin_routes.router)
app.include_router(webhook_routes.router)
# The React app, built from web/ (npm run build); its page is also served at /. check_dir: the API still starts without a build.
app.mount("/app", StaticFiles(directory=config.ROOT / "static" / "app", html=True, check_dir=False), name="web")


class SessionRef(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    session_id: str = Field(min_length=1, max_length=100)


class Turn(SessionRef):
    text: str = Field(min_length=1, max_length=2000)
    speak: bool = False
    state: str | None = Field(default=None, max_length=saved_state.MAX_STATE_CHARS)  # from the last response
    stt_confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class Action(SessionRef):
    type: Literal[actions.TYPES]
    value: Any = None
    state: str | None = Field(default=None, max_length=saved_state.MAX_STATE_CHARS)
    speak: bool = False


class Resume(SessionRef):
    state: str | None = Field(default=None, max_length=saved_state.MAX_STATE_CHARS)


class AgentReply(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    text: str = Field(min_length=1, max_length=1000)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(config.ROOT / "static" / "app" / "index.html")


@app.get("/classic")
async def classic_page() -> FileResponse:
    """The first, single-file page."""
    return FileResponse(config.ROOT / "static" / "index.html")


@app.get("/agent")
async def agent_page() -> FileResponse:
    return FileResponse(config.ROOT / "static" / "agent.html")


@app.get("/replays/{name}")
async def replay_file(name: str) -> FileResponse:
    path = (config.ROOT / "static" / "replays" / name).resolve()
    if path.parent != (config.ROOT / "static" / "replays").resolve() or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path)


@app.get("/api/config")
async def get_config() -> dict:
    return {"offline": config.OFFLINE, "groq": bool(config.GROQ_API_KEY),
            # Serverless functions can't hold a stream open for long, so the page polls instead.
            "stream": not config.ON_VERCEL,
            "languages": {code: lang.name(code) for code in lang.LANGUAGES},
            "budget_limit_inr": config.BUDGET_LIMIT_INR, "total_inr": round(budget.ledger.total, 4)}


@app.post("/api/turn")
async def turn(body: Turn) -> dict:
    return await pipeline.run_turn(
        body.session_id,
        body.text,
        speak=body.speak,
        state=body.state,
        stt_confidence=body.stt_confidence,
    )


@app.post("/api/action")
async def action(body: Action) -> dict:
    """A button tap: server rules only, never Groq."""
    return await pipeline.run_action(body.session_id, body.type, body.value, state=body.state, speak=body.speak)


@app.post("/api/voice")
async def voice(audio: Annotated[UploadFile, File()], session_id: Annotated[str, Form(min_length=1, max_length=100)],
                duration_ms: Annotated[int, Form(ge=0, le=60_000)] = 0,
                text: Annotated[str, Form(max_length=2000)] = "",
                state: Annotated[str | None, Form(max_length=saved_state.MAX_STATE_CHARS)] = None) -> dict:
    """One push-to-talk recording: STT, then the same turn as typed text, spoken back."""
    started = time.perf_counter()
    data = await audio.read()
    if not data or len(data) > MAX_AUDIO_BYTES:
        raise HTTPException(413 if data else 400, "Recording is empty or too long.")
    language, stt_ms = None, None
    try:
        heard = await sarvam.stt(session_id, data, audio.filename or "speech.webm",
                                 audio.content_type or "audio/webm", duration_ms / 1000)
        transcript, language = heard["transcript"], heard["language_code"]
        stt_ms = int((time.perf_counter() - started) * 1000)
    except budget.BudgetStop:
        stop = {"id": f"evt_stop_{time.time_ns()}", "ts": time.time(), "session_id": session_id,
                "type": "budget_stop", "total_inr": round(budget.ledger.total, 4),
                "limit_inr": config.BUDGET_LIMIT_INR}
        bus.publish(stop)
        transcript = text.strip()
        if not transcript:  # nobody heard the customer, so never put words in their mouth
            return {"session_id": session_id, "transcript": "", "reply": None, "events": [stop], "fires": [],
                    "paused": handoff.is_paused(session_id), "heard_nothing": True}
    except sarvam.Unavailable as e:
        if not config.OFFLINE:
            raise HTTPException(502, f"Speech recognition failed: {e}")
        transcript = text.strip() or CANNED_TRANSCRIPT
    if not transcript:
        return {"session_id": session_id, "transcript": "", "reply": None, "events": [], "fires": [],
                "paused": handoff.is_paused(session_id), "heard_nothing": True}
    return await pipeline.run_turn(session_id, transcript, language=language, speak=True,
                                   stt_ms=stt_ms, started=started, state=state)


@app.post("/api/resume")
async def resume(body: Resume) -> dict:
    return await pipeline.resume(body.session_id, body.state)


@app.get("/api/messages")
async def customer_messages(session_id: str, after: float = 0.0) -> dict:
    """What the human agent said since `after`, for a customer page that can't stream."""
    return {"paused": handoff.is_paused(session_id),
            "messages": [m for m in desk.messages(session_id, after) if m["from"] in ("agent", "system")]}


@app.get("/api/track")
async def track_session(session_id: str) -> dict:
    return {"items": [{**t, "can_cancel": selling.can_cancel(t["kind"], t["stage"])}
                      for t in tracking.for_session(session_id)]}


@app.get("/api/track/{item_id}")
async def track_item(item_id: str) -> dict:
    status = tracking.status(item_id.upper())
    if not status:
        raise HTTPException(404, "Unknown order, ride or ticket.")
    return status


@app.get("/api/desk")
async def desk_cases() -> dict:
    return {"cases": desk.cases()}


@app.get("/api/desk/{session_id}")
async def desk_case(session_id: str, after: float = 0.0) -> dict:
    case = desk.case(session_id)
    if not case:
        raise HTTPException(404, "No such case.")
    return {**desk.summary(case), "paused": handoff.is_paused(session_id),
            "messages": desk.messages(session_id, after)}


@app.post("/api/desk/{session_id}/reply")
async def desk_reply(session_id: str, body: AgentReply) -> dict:
    if not handoff.is_paused(session_id) or not (msg := desk.add(session_id, "agent", body.text)):
        raise HTTPException(409, "This customer is not waiting for a person.")
    pipeline.session_for(session_id).history.append({"role": "assistant", "content": f"[Human agent] {body.text}"})
    pipeline.touch(session_id)
    sessionlog.write(session_id, {"agent_message": body.text})
    return msg


@app.post("/api/desk/{session_id}/release")
async def desk_release(session_id: str) -> dict:
    handoff.resume(session_id)
    desk.close(session_id)
    pipeline.touch(session_id)
    return {"session_id": session_id, "paused": False}


@app.get("/api/db/bookings")
async def db_bookings(limit: int = 50) -> dict:
    """View recent bookings, food orders, conflicts, and handoffs saved in MySQL."""
    return db.list_records(limit=limit)


@app.get("/api/session/{session_id}/log")
async def session_log(session_id: str) -> dict:
    return {"session_id": session_id, "turns": sessionlog.read(session_id)}


async def _event_stream() -> AsyncIterator[str]:
    q = bus.subscribe()
    try:
        yield ": connected\n\n"
        while True:
            try:
                event = await asyncio.wait_for(q.get(), PING_SECONDS)
                yield f"data: {json.dumps(event)}\n\n"
            except asyncio.TimeoutError:
                yield ": ping\n\n"
    finally:
        bus.unsubscribe(q)


@app.get("/events")
async def events() -> StreamingResponse:
    return StreamingResponse(_event_stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache"})


def _add_endpoint(name: str) -> None:
    @app.post(f"/endpoints/{name.replace('_', '-')}", name=name)
    async def endpoint(slots: Annotated[dict, Body()]) -> dict:
        return services.fire(name, slots, source="http")["response"]


for _name in services.SERVICES:
    _add_endpoint(_name)
