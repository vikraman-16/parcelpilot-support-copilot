"""Picks tier1 (Gemini) vs tier2 (Claude) before any model runs.

Plain keyword/pattern matching, not another model call. Same bias as the
rest of this codebase toward cheap rules over LLM calls when a rule is good
enough (BM25 in retrieval.py, the rule-based signals.py). Free, and there's
nothing nondeterministic left to debug.

Errs toward tier2 -- anything that isn't clearly a plain lookup falls
through to Claude. Doesn't matter much either way, honestly, since tier1
never gets calculation or action tools regardless (tools/definitions.py,
TIER1_TOOLS), so a misrouted turn still can't do anything it shouldn't.
"""
from __future__ import annotations

import re
from typing import Literal

Tier = Literal["tier1", "tier2"]

# A specific order/ticket almost always means "look this record up, compute
# something, and/or decide on an action" -- send it straight to Claude.
_RECORD_ID_RE = re.compile(r"\b(ORD|TKT)-\d+\b", re.IGNORECASE)

_TIER2_KEYWORDS = [
    # money / calculation
    "fee", "credit", "refund", "charge", "compensat", "reimburse", "waive",
    "cancel",  # cancellation fee logic
    # actions
    "escalate", "escalation", "create a", "update the", "assign", "follow up",
    "follow-up", "followup", "task", "notify",
    # contract / SLA judgment calls tied to a specific situation. Deliberately
    # NOT a bare "sla" -- "what's the P1 SLA for Enterprise?" is a plain
    # policy-table lookup (tier1); "breach"/"override"/"contract" imply a
    # specific case that needs cross-referencing (tier2).
    "contract", "agreement", "override", "breach", "approval",
    "manager", "eligib",
]


def classify_tier(message: str) -> Tier:
    text = message.lower()
    if _RECORD_ID_RE.search(message):
        return "tier2"
    if any(keyword in text for keyword in _TIER2_KEYWORDS):
        return "tier2"
    return "tier1"
