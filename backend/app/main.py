from __future__ import annotations

from contextlib import asynccontextmanager

import anthropic
import groq
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from google.genai import errors as genai_errors

from . import config
from .agent import AgentContext, run_agent
from .auth import Scope, list_users, require_scope
from .ingestion import structured
from .ingestion.docs import load_documents
from .jsonsafe import to_json_safe
from .retrieval import DocumentIndex
from .schemas import ChatRequest, ChatResponse
from .signals import compute_signals
from .tools.actions import ActionStore

_state: dict = {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    store = structured.load_store()
    chunks = load_documents()
    index = DocumentIndex(chunks)
    action_store = ActionStore()
    _state["store"] = store
    _state["index"] = index
    _state["action_store"] = action_store
    _state["ctx"] = AgentContext(store=store, index=index, action_store=action_store)
    yield


app = FastAPI(title="ParcelPilot Support Copilot", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


def get_ctx() -> AgentContext:
    return _state["ctx"]


@app.get("/api/users")
def api_users():
    return {"users": list_users()}


@app.get("/api/me")
def api_me(scope: Scope = Depends(require_scope)):
    store: structured.Store = _state["store"]
    accounts = structured.list_accounts(store, scope.account_scope)
    return {
        "user_id": scope.user_id,
        "name": scope.name,
        "title": scope.title,
        "role": scope.role,
        "accounts": to_json_safe(accounts),
        "snapshot_time": config.SNAPSHOT.now.isoformat() if config.SNAPSHOT.now else None,
    }


@app.post("/api/chat", response_model=ChatResponse)
def api_chat(req: ChatRequest, scope: Scope = Depends(require_scope)):
    if not config.ANTHROPIC_API_KEY:
        raise HTTPException(status_code=500, detail="ANTHROPIC_API_KEY is not set on the server.")
    ctx: AgentContext = get_ctx()
    conversation = [{"role": t.role, "content": t.content} for t in req.history]
    conversation.append({"role": "user", "content": req.message})
    try:
        result = run_agent(ctx, scope, conversation)
    except anthropic.APIStatusError as exc:
        # e.g. insufficient credit balance, invalid key, rate limit -- surface
        # the provider's own message rather than a bare 500 the frontend
        # can't render.
        raise HTTPException(status_code=502, detail=f"Claude API error: {exc.message}") from exc
    except genai_errors.APIError as exc:
        raise HTTPException(status_code=502, detail=f"Gemini API error: {exc.message}") from exc
    except groq.APIStatusError as exc:
        raise HTTPException(status_code=502, detail=f"Groq API error: {exc}") from exc
    return ChatResponse(
        reply=result.reply,
        trace=[{"tool": t.tool, "input": to_json_safe(t.input), "result_summary": t.result_summary} for t in result.trace],
        pending_actions=to_json_safe(result.pending_actions),
        tier=result.tier,
        model=result.model,
        routing_note=result.routing_note,
    )


@app.post("/api/actions/{action_id}/confirm")
def api_confirm_action(action_id: str, scope: Scope = Depends(require_scope)):
    action_store: ActionStore = _state["action_store"]
    store: structured.Store = _state["store"]

    action = action_store.get(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Unknown or already-resolved action.")

    confirmed = action_store.confirm(action_id)
    if confirmed is None:
        raise HTTPException(status_code=409, detail=f"Action already {action.status}.")

    # Mocked side effect: update_ticket mutates the in-memory ticket status so
    # the effect is visible for the rest of the session. Other action types
    # have no local table to mutate beyond the append-only actions log.
    if confirmed.action_type == "update_ticket":
        ticket_id = confirmed.payload["ticket_id"]
        mask = store.tickets["ticket_id"] == ticket_id
        if mask.any():
            store.tickets.loc[mask, "status"] = confirmed.payload["new_status"]

    return {
        "action_id": confirmed.action_id,
        "status": confirmed.status,
        "action_type": confirmed.action_type,
        "payload": confirmed.payload,
    }


@app.post("/api/actions/{action_id}/cancel")
def api_cancel_action(action_id: str, scope: Scope = Depends(require_scope)):
    action_store: ActionStore = _state["action_store"]
    action = action_store.cancel(action_id)
    if action is None:
        raise HTTPException(status_code=404, detail="Unknown or already-resolved action.")
    return {"action_id": action.action_id, "status": action.status}


@app.get("/api/signals")
def api_signals(scope: Scope = Depends(require_scope)):
    store: structured.Store = _state["store"]
    signals = compute_signals(store)
    if scope.account_scope is not None:
        signals = [s for s in signals if any(a in scope.account_scope for a in s["accounts"])]
    return {"signals": to_json_safe(signals), "snapshot_time": config.SNAPSHOT.now.isoformat()}


# Serve the static frontend last so /api/* routes above take precedence.
app.mount("/", StaticFiles(directory=str(config.REPO_ROOT / "frontend"), html=True), name="frontend")
