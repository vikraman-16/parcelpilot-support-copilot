"""State-changing action tools: create_escalation, update_ticket,
create_follow_up_task.

None of these execute immediately. Calling one creates a `PendingAction` and
returns `awaiting_confirmation` to the model, which must relay that to the user
in its reply. The action only actually runs when the user clicks Confirm in the
UI, which hits POST /api/actions/{id}/confirm -- a plain HTTP endpoint gated on
an explicit human click, not on anything the model decides. That's what makes
"confirmation before actions" a real backend guarantee instead of a prompt
instruction the model could skip under pressure.

Actions are mocked: "executing" one appends a line to data/actions_log.jsonl
and, for update_ticket, mutates the in-memory tickets DataFrame so the effect
is visible for the rest of the session.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Literal, Optional

from .. import config
from ..auth import Scope

ActionType = Literal["create_escalation", "update_ticket", "create_follow_up_task"]


@dataclass
class PendingAction:
    action_id: str
    action_type: ActionType
    payload: dict
    requested_by: str
    created_at: str
    status: str = "pending"  # pending | confirmed | cancelled


class ActionStore:
    """In-memory pending-action queue, shared for the process lifetime.

    A real system would persist this (DB row per pending action, TTL, etc.);
    in-memory is sufficient for a single-process assessment demo.
    """

    def __init__(self):
        self._pending: dict[str, PendingAction] = {}

    def create(self, action_type: ActionType, payload: dict, scope: Scope) -> PendingAction:
        action_id = uuid.uuid4().hex[:10]
        action = PendingAction(
            action_id=action_id,
            action_type=action_type,
            payload=payload,
            requested_by=scope.user_id,
            created_at=datetime.utcnow().isoformat() + "Z",
        )
        self._pending[action_id] = action
        return action

    def get(self, action_id: str) -> Optional[PendingAction]:
        return self._pending.get(action_id)

    def confirm(self, action_id: str) -> Optional[PendingAction]:
        action = self._pending.get(action_id)
        if not action or action.status != "pending":
            return None
        action.status = "confirmed"
        _append_log(action)
        return action

    def cancel(self, action_id: str) -> Optional[PendingAction]:
        action = self._pending.get(action_id)
        if not action or action.status != "pending":
            return None
        action.status = "cancelled"
        return action


def _append_log(action: PendingAction) -> None:
    config.ACTIONS_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(config.ACTIONS_LOG_FILE, "a", encoding="utf-8") as f:
        f.write(json.dumps(asdict(action)) + "\n")


# ---------------------------------------------------------------------------
# Tool entry points (called from the agent loop). Each returns the
# awaiting-confirmation envelope; the actual mutation happens in main.py's
# /api/actions/{id}/confirm handler, which calls the matching `apply_*`
# function below once a human confirms.
# ---------------------------------------------------------------------------

def propose_create_escalation(store: ActionStore, scope: Scope, *, ticket_id: str, reason: str, urgency: str) -> dict:
    action = store.create(
        "create_escalation",
        {"ticket_id": ticket_id, "reason": reason, "urgency": urgency},
        scope,
    )
    return {
        "status": "awaiting_confirmation",
        "action_id": action.action_id,
        "summary": f"Escalate {ticket_id} ({urgency}): {reason}",
    }


def propose_update_ticket(store: ActionStore, scope: Scope, *, ticket_id: str, new_status: str, note: str) -> dict:
    action = store.create(
        "update_ticket",
        {"ticket_id": ticket_id, "new_status": new_status, "note": note},
        scope,
    )
    return {
        "status": "awaiting_confirmation",
        "action_id": action.action_id,
        "summary": f"Update {ticket_id} -> status={new_status}: {note}",
    }


def propose_create_follow_up_task(store: ActionStore, scope: Scope, *, account_id: str, description: str, due_note: str) -> dict:
    action = store.create(
        "create_follow_up_task",
        {"account_id": account_id, "description": description, "due_note": due_note},
        scope,
    )
    return {
        "status": "awaiting_confirmation",
        "action_id": action.action_id,
        "summary": f"Follow-up for {account_id}: {description} ({due_note})",
    }
