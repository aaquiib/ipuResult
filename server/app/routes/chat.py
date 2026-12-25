"""Natural Language SQL Academic Assistant. Admin-only.

A plain-English question goes through the v3 workflow in app/agent/ (see
app/agent/graph.py): the LLM describes the question as a frame with the
user's words as evidence, code checks it and resolves names to ids, the LLM
writes one query over three semantic views, code validates it against the
resolved scope, runs it read-only, checks the result and renders the answer.

Safety is layered:
  1. the endpoint requires the super-admin session cookie;
  2. write requests and off-topic questions never reach the SQL step;
  3. the SQL is parsed: one SELECT over the three views only, no dangerous
     functions, filters must match the resolved scope exactly;
  4. execution is read-only with a statement timeout, capped at 50 rows
     (a dedicated SELECT-only database user when DATABASE_URL_READONLY is set).

The response carries the status (answer, question back to the user, not
found, ...), the one SQL query that ran, how the question was handled, and an
opaque `state` token the browser sends back with the next question.
"""
from typing import List, Optional

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.agent.conversation import chat_turn
from app.auth import AdminPrincipal, require_super_admin
from app.config import LLM_API_KEY

router = APIRouter(prefix="/api/admin", tags=["assistant"])


class ChatMessage(BaseModel):
    role: str      # "user" | "assistant"
    content: str


class ChatBody(BaseModel):
    question: str
    history: List[ChatMessage] = []
    state: Optional[str] = None


@router.post("/chat")
def chat(body: ChatBody, _admin: AdminPrincipal = Depends(require_super_admin)):
    if not LLM_API_KEY:
        return JSONResponse(
            {"error": "No LLM key is configured on the server (OPENAI_API_KEY or GROQ_API_KEY)."},
            status_code=503)
    try:
        return chat_turn(body.question[:2000], [m.model_dump() for m in body.history], body.state)
    except Exception as e:
        return JSONResponse({"error": f"Assistant request failed: {str(e)[:300]}"}, status_code=502)
