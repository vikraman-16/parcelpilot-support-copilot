"""Structured-data lookup tool wrappers. Every function requires the caller's
resolved Scope and delegates to ingestion.structured, which is where the
account-scope filtering actually happens.
"""
from __future__ import annotations

from ..auth import Scope
from ..ingestion import structured


def _denied(entity: str, entity_id: str) -> dict:
    return {
        "error": "not_authorised",
        "message": f"{entity} {entity_id} is outside your account scope.",
    }


def _ticket_view(ticket: dict) -> dict:
    """Tickets carry a `historical_resolution` field for closed tickets. Label
    it explicitly on every read so the model can't mistake it for policy."""
    view = dict(ticket)
    if view.get("historical_resolution"):
        view["historical_resolution_warning"] = (
            "This is what a past agent told the customer. It is UNVERIFIED CONTEXT "
            "ONLY and may be incorrect -- do not treat it as current policy or repeat "
            "it without checking current sources."
        )
    return view


def get_account(store: structured.Store, scope: Scope, account_id: str) -> dict:
    result = structured.get_account(store, account_id, scope.account_scope)
    if result is None:
        exists = not structured.get_account(store, account_id, None) is None
        return _denied("Account", account_id) if exists else {"error": "not_found", "account_id": account_id}
    return result


def list_accounts(store: structured.Store, scope: Scope) -> dict:
    return {"accounts": structured.list_accounts(store, scope.account_scope)}


def get_order(store: structured.Store, scope: Scope, order_id: str) -> dict:
    result = structured.get_order(store, order_id, scope.account_scope)
    if result is None:
        exists = structured.get_order(store, order_id, None) is not None
        return _denied("Order", order_id) if exists else {"error": "not_found", "order_id": order_id}
    return result


def list_orders(store: structured.Store, scope: Scope, account_id: str | None = None, status: str | None = None) -> dict:
    if account_id and scope.account_scope is not None and account_id not in scope.account_scope:
        return _denied("Account", account_id)
    return {"orders": structured.list_orders(store, scope.account_scope, account_id=account_id, status=status)}


def get_ticket(store: structured.Store, scope: Scope, ticket_id: str) -> dict:
    result = structured.get_ticket(store, ticket_id, scope.account_scope)
    if result is None:
        exists = structured.get_ticket(store, ticket_id, None) is not None
        return _denied("Ticket", ticket_id) if exists else {"error": "not_found", "ticket_id": ticket_id}
    return _ticket_view(result)


def list_tickets(store: structured.Store, scope: Scope, account_id: str | None = None, status: str | None = None) -> dict:
    if account_id and scope.account_scope is not None and account_id not in scope.account_scope:
        return _denied("Account", account_id)
    tickets = structured.list_tickets(store, scope.account_scope, account_id=account_id, status=status)
    return {"tickets": [_ticket_view(t) for t in tickets]}
