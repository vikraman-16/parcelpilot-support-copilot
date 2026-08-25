import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.auth import resolve_scope
from app.ingestion import structured
from app.tools import structured_lookup


@pytest.fixture(scope="module")
def store():
    return structured.load_store()


def test_agent_role_sees_all_accounts(store):
    scope = resolve_scope("rohit")
    result = structured_lookup.list_accounts(store, scope)
    ids = {a["account_id"] for a in result["accounts"]}
    assert ids == {"ACCT-001", "ACCT-002", "ACCT-003", "ACCT-004"}


def test_csm_scoped_to_owned_accounts(store):
    scope = resolve_scope("priya.mehta")
    result = structured_lookup.list_accounts(store, scope)
    ids = {a["account_id"] for a in result["accounts"]}
    assert ids == {"ACCT-001", "ACCT-004"}


def test_csm_cannot_read_out_of_scope_account(store):
    scope = resolve_scope("priya.mehta")  # owns ACCT-001, ACCT-004
    result = structured_lookup.get_account(store, scope, "ACCT-002")
    assert result.get("error") == "not_authorised"


def test_csm_cannot_read_out_of_scope_order(store):
    scope = resolve_scope("arjun.rao")  # owns ACCT-002 only
    result = structured_lookup.get_order(store, scope, "ORD-1001")  # belongs to ACCT-001
    assert result.get("error") == "not_authorised"


def test_csm_cannot_list_out_of_scope_tickets_by_account_filter(store):
    scope = resolve_scope("neha.kapoor")  # owns ACCT-003 only
    result = structured_lookup.list_tickets(store, scope, account_id="ACCT-001")
    assert result.get("error") == "not_authorised"


def test_csm_in_scope_order_is_readable(store):
    scope = resolve_scope("priya.mehta")
    result = structured_lookup.get_order(store, scope, "ORD-1001")
    assert result["order_id"] == "ORD-1001"


def test_unknown_user_rejected():
    with pytest.raises(Exception):
        resolve_scope("nobody")


def test_historical_resolution_carries_warning(store):
    scope = resolve_scope("rohit")
    result = structured_lookup.get_ticket(store, scope, "TKT-450")
    assert result["historical_resolution"]
    assert "historical_resolution_warning" in result
