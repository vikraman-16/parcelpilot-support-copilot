"""Mock auth. Real deployment would sit behind ParcelPilot's SSO instead --
the frontend's user picker just sends an `X-User-Id` header, and this module
turns it into a `Scope` everything else trusts. If this ever gets wired to
real auth, only the resolution step here changes; every tool downstream
already enforces whatever `Scope` it's handed, so nothing else has to move.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Optional

from fastapi import Header, HTTPException

from . import config

with open(config.USERS_FILE, "r", encoding="utf-8") as f:
    _USERS_RAW = json.load(f)["users"]

_USERS_BY_ID = {u["id"]: u for u in _USERS_RAW}


@dataclass
class Scope:
    user_id: str
    name: str
    title: str
    role: str
    account_scope: Optional[list[str]]  # None = unrestricted


def list_users() -> list[dict]:
    return [
        {"id": u["id"], "name": u["name"], "title": u["title"], "role": u["role"]}
        for u in _USERS_RAW
    ]


def resolve_scope(user_id: str) -> Scope:
    user = _USERS_BY_ID.get(user_id)
    if not user:
        raise HTTPException(status_code=401, detail=f"Unknown user id: {user_id!r}")
    return Scope(
        user_id=user["id"],
        name=user["name"],
        title=user["title"],
        role=user["role"],
        account_scope=user["account_scope"],
    )


def require_scope(x_user_id: str = Header(...)) -> Scope:
    return resolve_scope(x_user_id)
