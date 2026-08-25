"""Problem 1 (Proactive Issue Detection): rule-based scan over the loaded
tickets/orders, run fresh on each request (the dataset is tiny -- no caching
needed). Deliberately NOT another LLM call: deterministic, free, and easy to
unit test. See ARCHITECTURE.md for the trade-off discussion.

Three signal families, each grounded in the supplied documents:
  1. SLA breach/near-breach on open tickets, using the same source-precedence
     idea as the chat agent (contract override first, else the current
     Support Policy v3 default by plan).
  2. Known-issue clustering: tickets whose text matches a current KI from the
     Product Operations Guide, grouped by account (recurring vs. cross-account).
  3. Proactive credit candidates: orders that are service-credit-eligible under
     the default SOP (calculations.calculate_service_credit) but have no
     matching open/closed ticket on that account discussing the delay -- i.e.
     the customer hasn't complained yet but may be owed a credit.

SLA-target resolution note: contract overrides here are a small structured
table (`CONTRACT_SLA_MINUTES`) transcribed from the two supplied agreements,
not re-parsed from PDF prose on every request -- a deliberate simplification
for a fast, testable dashboard. A production version would resolve targets
through the same retrieval-backed path the chat agent uses, or from an
ops-maintained SLA table instead of scraping contract text. "Business
hours/days" are treated as flat elapsed time for this demo (no business
calendar) -- also called out in ARCHITECTURE.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from . import config
from .ingestion import structured
from .tools import calculations

# Plan defaults, from 01_Support_Policy_v3_CURRENT section 3 (minutes).
DEFAULT_SLA_MINUTES = {
    ("Enterprise", "P1"): 30, ("Enterprise", "P2"): 120, ("Enterprise", "P3"): 480,
    ("Growth", "P1"): 120, ("Growth", "P2"): 240, ("Growth", "P3"): 960,
    ("Standard", "P1"): 240, ("Standard", "P2"): 480, ("Standard", "P3"): 960,
}

# Per-account contract overrides, from 05_Northstar... section 1 and
# 06_LumenWorks... section 1 (minutes). LumenWorks' numbers happen to match
# the Growth defaults -- its contract mainly adds the no-weekend-coverage
# caveat, which this simplified minute-based model doesn't represent.
CONTRACT_SLA_MINUTES = {
    "ACCT-001": {"P1": 15, "P2": 60, "P3": 480},
    "ACCT-002": {"P1": 120, "P2": 240, "P3": 960},
}

KNOWN_ISSUE_KEYWORDS = {
    "KI-208": {
        "label": "Bulk Upload failures on large CSVs",
        "keywords": ["bulk upload", "csv"],
    },
    "KI-211": {
        "label": "SwiftShip pickup webhook delay",
        "keywords": ["still shows booked", "swiftship", "webhook"],
    },
}

P1_KEYWORDS = [
    "all shipment creation", "outage", "cannot create any", "complete failure",
    "credential exposure", "api key exposure", "security incident", "suspected credential",
    "possible api key",
]
P2_KEYWORDS = ["bulk upload fails", "major feature", "materially degraded", "unavailable"]

CREDIT_TICKET_KEYWORDS = ["pickup", "delay", "carrier", "late", "credit"]


@dataclass
class Signal:
    signal_type: str
    severity: str  # P1 | P2 | P3 | info
    title: str
    detail: str
    accounts: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    suggested_action: str = ""


def infer_severity(subject: str, description: str) -> str:
    text = f"{subject} {description}".lower()
    if any(k in text for k in P1_KEYWORDS):
        return "P1"
    if any(k in text for k in P2_KEYWORDS):
        return "P2"
    return "P3"


def _sla_minutes(account: dict, severity: str) -> int:
    override = CONTRACT_SLA_MINUTES.get(account["account_id"])
    if override:
        return override[severity]
    return DEFAULT_SLA_MINUTES[(account["plan"], severity)]


def sla_breach_signals(store: structured.Store) -> list[Signal]:
    now = config.SNAPSHOT.now
    signals: list[Signal] = []
    open_tickets = store.tickets[store.tickets["status"].str.lower() == "open"]

    for _, ticket in open_tickets.iterrows():
        account_rows = store.accounts[store.accounts["account_id"] == ticket["account_id"]]
        if account_rows.empty:
            continue
        account = account_rows.iloc[0]
        severity = infer_severity(ticket["subject"], ticket["description"])
        target_minutes = _sla_minutes(account, severity)
        elapsed_minutes = (now - ticket["created_at"]).total_seconds() / 60.0
        source = "contract" if account["account_id"] in CONTRACT_SLA_MINUTES else "Support Policy v3 default"

        if elapsed_minutes > target_minutes:
            signals.append(
                Signal(
                    signal_type="sla_breach",
                    severity=severity,
                    title=f"{severity} SLA breached: {ticket['ticket_id']} ({account['account_name']})",
                    detail=(
                        f"'{ticket['subject']}' opened {elapsed_minutes:.0f} min ago; "
                        f"{severity} target is {target_minutes} min ({source})."
                    ),
                    accounts=[account["account_id"]],
                    evidence=[ticket["ticket_id"]],
                    suggested_action="Escalate immediately -- target already breached.",
                )
            )
        elif elapsed_minutes > 0.8 * target_minutes:
            signals.append(
                Signal(
                    signal_type="sla_near_breach",
                    severity=severity,
                    title=f"{severity} SLA approaching: {ticket['ticket_id']} ({account['account_name']})",
                    detail=(
                        f"'{ticket['subject']}' opened {elapsed_minutes:.0f} min ago, "
                        f"{severity} target is {target_minutes} min ({source})."
                    ),
                    accounts=[account["account_id"]],
                    evidence=[ticket["ticket_id"]],
                    suggested_action="Prioritise a response before the target is breached.",
                )
            )
    return signals


def known_issue_cluster_signals(store: structured.Store) -> list[Signal]:
    signals: list[Signal] = []
    for ki_id, meta in KNOWN_ISSUE_KEYWORDS.items():
        matches = []
        for _, ticket in store.tickets.iterrows():
            text = f"{ticket['subject']} {ticket['description']}".lower()
            if any(kw in text for kw in meta["keywords"]):
                matches.append(ticket)
        if len(matches) < 2:
            continue
        accounts = sorted({t["account_id"] for t in matches})
        pattern = "cross-account" if len(accounts) > 1 else "recurring on one account"
        signals.append(
            Signal(
                signal_type="known_issue_cluster",
                severity="P2",
                title=f"{ki_id} cluster ({pattern}): {meta['label']}",
                detail=f"{len(matches)} tickets reference {ki_id}-like symptoms across {len(accounts)} account(s).",
                accounts=accounts,
                evidence=[t["ticket_id"] for t in matches],
                suggested_action=f"Confirm against {ki_id} status in the Product Operations Guide; consider a proactive customer note if still open.",
            )
        )
    return signals


def proactive_credit_signals(store: structured.Store) -> list[Signal]:
    signals: list[Signal] = []
    for _, order in store.orders.iterrows():
        result = calculations.calculate_service_credit(order.to_dict())
        if not result.get("eligible_under_default_policy"):
            continue
        account_tickets = store.tickets[store.tickets["account_id"] == order["account_id"]]
        has_related_ticket = any(
            any(kw in f"{t['subject']} {t['description']}".lower() for kw in CREDIT_TICKET_KEYWORDS)
            for _, t in account_tickets.iterrows()
        )
        if has_related_ticket:
            continue
        account_rows = store.accounts[store.accounts["account_id"] == order["account_id"]]
        account_name = account_rows.iloc[0]["account_name"] if not account_rows.empty else order["account_id"]
        signals.append(
            Signal(
                signal_type="proactive_credit_candidate",
                severity="info",
                title=f"Possible unclaimed service credit: {order['order_id']} ({account_name})",
                detail=(
                    f"Default-policy credit of INR {result['default_credit_inr']:.0f} looks applicable "
                    f"({result['basis']}) but no open/closed ticket for this account mentions the delay."
                ),
                accounts=[order["account_id"]],
                evidence=[order["order_id"]],
                suggested_action="Consider proactively notifying the customer rather than waiting for a complaint.",
            )
        )
    return signals


_SEVERITY_RANK = {"P1": 0, "P2": 1, "P3": 2, "info": 3}


def compute_signals(store: structured.Store) -> list[dict]:
    all_signals = sla_breach_signals(store) + known_issue_cluster_signals(store) + proactive_credit_signals(store)
    all_signals.sort(key=lambda s: (_SEVERITY_RANK.get(s.severity, 9), s.signal_type))
    return [
        {
            "signal_type": s.signal_type,
            "severity": s.severity,
            "title": s.title,
            "detail": s.detail,
            "accounts": s.accounts,
            "evidence": s.evidence,
            "suggested_action": s.suggested_action,
        }
        for s in all_signals
    ]
