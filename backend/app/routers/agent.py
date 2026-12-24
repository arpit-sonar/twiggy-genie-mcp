"""Door #3: the Genie agent, streamed to the browser as SSE.

Wire format :

    event: tool_call    {"name": "search_restaurants", "args": {...}}
    event: tool_result  {"name": "add_to_cart", "ok": false,
                         "code": "allergen_blocked", "detail": "..."}
    event: cart         {<the same cart view REST returns>}
    event: token        {"text": "partial assistant sentence"}
    event: done         {"message": "...", "cart": {...}, "confirmation_id": "..."|null}

Note on POST + SSE: `EventSource` can only GET, so the browser uses `fetch()`
and reads the body as a stream (see frontend/src/api.js). Auth is the same
bearer token as every other endpoint -- no cookies, no session.
"""
from __future__ import annotations

import json
from typing import Iterator

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from ..agent.loop import loop_events
from ..auth import get_current_user
from ..db import get_db
from ..models import User


router = APIRouter(prefix="/api/agent", tags=["agent"])


class ChatIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[dict] = Field(default_factory=list)

def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


@router.post("/chat")
def chat(
    body: ChatIn,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    """Stream one agent turn for the authenticated user."""

    def gen() -> Iterator[str]:
        try:
            for event, payload in loop_events(db, user, body.message,body.history):
                yield _sse(event, payload)
        except Exception as exc:
            yield _sse("error", {"detail": f"{type(exc).__name__}: {exc}"})

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",  
        },
    )
