"""One chat turn, as the API serves it, with the conversation state kept by the browser.

Between turns v3 needs two things besides the message history:
  - the last checked frame ("frame memory": values the user confirmed earlier);
  - the values a confirmation question asked about (so a plain "yes" confirms them).

They travel as an opaque `state` token: the server returns it, the browser
sends it back with the next question. The token is signed with AUTH_SECRET,
because the frame check trusts it as "confirmed earlier": a token that was
altered (or signed with another secret) is ignored, never trusted.
"""
import base64
import hashlib
import hmac
import json

from app.agent.frame import Frame
from app.agent.graph import get_agent, run
from app.agent.results import is_compact, table
from app.config import AUTH_SECRET, LLM_MODEL

MAX_HISTORY = 10


def _sign(payload: bytes) -> str:
    return hmac.new(AUTH_SECRET.encode(), payload, hashlib.sha256).hexdigest()


def pack_state(frame, pending):
    payload = json.dumps({"frame": frame.model_dump() if frame is not None else None, "pending": pending or None},
                         sort_keys=True).encode()
    return base64.urlsafe_b64encode(payload).decode() + "." + _sign(payload)


def unpack_state(token):
    """(previous_frame, pending), or (None, None) for a missing, altered or unreadable token."""
    if not token or not AUTH_SECRET or "." not in token:
        return None, None
    body, sig = token.rsplit(".", 1)
    try:
        payload = base64.urlsafe_b64decode(body.encode())
    except ValueError:
        return None, None
    if not hmac.compare_digest(_sign(payload), sig):
        return None, None
    try:
        data = json.loads(payload)
        frame = Frame.model_validate(data["frame"]) if data.get("frame") else None
        return frame, data.get("pending")
    except (ValueError, KeyError, TypeError):
        return None, None


def history_entry(res):
    """What the assistant's turn looks like in the history the LLM reads next time: the interpretation,
    the answer (with roll numbers, so "those students" works) and any options offered."""
    text = (f"(Interpreted as: {res['interpreted']})\n" if res.get("interpreted") else "") + (res.get("answer") or "")
    return text + "".join(f"\n- {o}" for o in res.get("options") or [])


def chat_turn(question, history=(), state=None, agent=None):
    """Answer one question. Returns the JSON-ready response the API sends."""
    history = [{"role": m["role"], "content": (m.get("content") or "")[:4000]}
               for m in list(history)[-MAX_HISTORY:] if m.get("role") in ("user", "assistant")]
    previous_frame, pending = unpack_state(state)
    res = run(agent or get_agent(), question, history, previous_frame, pending)
    frame = res.get("frame") if res.get("frame") is not None else previous_frame
    df = res.get("df")
    show_table = res["status"] == "ok" and df is not None and not is_compact(df)
    return {
        "status": res["status"],
        "answer": res.get("answer"),
        "table": table(df, res.get("counts", ())) if show_table else None,
        "options": list(res.get("options") or []),
        "warnings": list(res.get("warnings") or []),
        "interpreted": res.get("interpreted"),
        "sql": res.get("sql"),
        "from_cache": bool(res.get("from_cache")),
        "model": LLM_MODEL,
        "state": pack_state(frame, res.get("pending")) if AUTH_SECRET else None,
        "history_entry": history_entry(res),
        "trace": list(res.get("trace") or []),
    }
