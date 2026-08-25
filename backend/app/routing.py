"""Two-tier model routing: classify each incoming chat turn as tier1 (simple,
read-only -- routed to Gemini Flash-Lite) or tier2 (routed to Claude) BEFORE
any model is called, per account/order/ticket lookups, calculations, or
actions.

Deterministic keyword/pattern heuristic rather than an LLM classification
call -- consistent with the rest of this codebase's bias toward cheap,
testable rules where one is good enough (see retrieval.py's BM25 choice and
signals.py's rule-based detection). It also means classification costs
nothing and never itself becomes a source of nondeterminism to debug.

The heuristic is deliberately conservative: it only routes to tier1 when it
finds NO signal that the turn needs a calculation, a state-changing action,
or reasoning over a specific order/ticket/contract. Anything ambiguous falls
through to tier2 (Claude), which has the full tool set and is the safer
default for financial or access-control-sensitive answers. Tier1 only ever
gets read-only document-search and structured-lookup tools (see
tools/definitions.py TIER1_TOOLS) -- so even a misrouted turn can't reach a
calculation or action tool it shouldn't have.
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
