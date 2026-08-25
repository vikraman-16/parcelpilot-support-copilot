import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.routing import classify_tier


def test_simple_policy_question_is_tier1():
    assert classify_tier("What's the P1 SLA for an Enterprise customer?") == "tier1"


def test_simple_lookup_is_tier1():
    assert classify_tier("List open tickets for ACCT-003") == "tier1"


def test_known_issue_lookup_is_tier1():
    assert classify_tier("What does KI-208 say about bulk upload failures?") == "tier1"


def test_order_id_reference_is_tier2():
    assert classify_tier("Can Northstar cancel ORD-1001 without a cancellation fee?") == "tier2"


def test_ticket_id_reference_is_tier2():
    assert classify_tier("What's the status of TKT-504?") == "tier2"


def test_credit_question_is_tier2():
    assert classify_tier("A pickup is three hours late because of carrier fault, should I get a service credit?") == "tier2"


def test_action_request_is_tier2():
    assert classify_tier("Please escalate this ticket to a manager") == "tier2"


def test_contract_question_is_tier2():
    assert classify_tier("Does LumenWorks' contract override the default cancellation fee?") == "tier2"


def test_case_insensitive():
    assert classify_tier("CAN NORTHSTAR CANCEL ord-1001 WITHOUT A FEE?") == "tier2"
