"""Serve the chat page and stream each Answer snapshot to it as server-sent events."""

import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field
from app.identity import COOKIE, browser_owner

from agent.answer import answer

STATIC = Path(__file__).resolve().parent / "static"
LIVE_RELOAD = os.environ.get("LIVE_RELOAD") == "1"
RELOAD_SCRIPT = '<script>new EventSource("/dev/reload").onmessage = () => location.reload();</script>'
app = FastAPI(title="Retail agent")


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=8000)
    chat_id: str = Field(min_length=1, max_length=200)
    user: str = ""  # compatibility only; never used to establish browser ownership


@app.get("/", response_class=HTMLResponse)
def page() -> str:
    html = (STATIC / "index.html").read_text()
    return html.replace("</body>", f"{RELOAD_SCRIPT}\n</body>") if LIVE_RELOAD else html


@app.post("/api/ask")
async def ask(body: Question, request: Request) -> StreamingResponse:
    owner, cookie = browser_owner(request.cookies.get(COOKIE))
    async def events():
        async for snapshot in answer(body.question, body.chat_id, owner):
            yield f"data: {snapshot.model_dump_json()}\n\n"
        yield "event: done\ndata: {}\n\n"

    response = StreamingResponse(events(), media_type="text/event-stream")
    response.set_cookie(COOKIE, cookie, httponly=True, samesite="strict",
                        secure=request.url.scheme == "https", max_age=60 * 60 * 24 * 30)
    return response


if LIVE_RELOAD:
    from watchfiles import awatch

    @app.get("/dev/reload")
    async def reload_events() -> StreamingResponse:
        """Tell open pages to reload whenever a file in app/static changes."""

        async def events():
            async for _ in awatch(STATIC):
                yield "data: reload\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")
