from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel


class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str


class ChatRequest(BaseModel):
    history: list[ChatTurn] = []
    message: str


class TraceStepOut(BaseModel):
    tool: str
    input: dict
    result_summary: str


class ChatResponse(BaseModel):
    reply: str
    trace: list[TraceStepOut]
    pending_actions: list[dict]
    tier: str
    model: str
    routing_note: str = ""


class ActionConfirmResponse(BaseModel):
    action_id: str
    status: str
    action_type: Optional[str] = None
    payload: Optional[dict] = None
