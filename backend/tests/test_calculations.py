import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.ingestion import structured
from app.tools import calculations


@pytest.fixture(scope="module")
def store():
    return structured.load_store()


def _order(store, order_id):
    match = store.orders[store.orders["order_id"] == order_id]
    return match.iloc[0].to_dict()


# -- Cancellation fee: default SOP only (no contract overrides applied) -----

def test_cancellation_fee_after_grace_window(store):
    result = calculations.calculate_cancellation_fee(_order(store, "ORD-1001"))
    assert result["default_fee_inr"] == 250
    assert result["requires_contract_check"] is True


def test_cancellation_fee_within_grace_window(store):
    result = calculations.calculate_cancellation_fee(_order(store, "ORD-3001"))
    assert result["default_fee_inr"] == 0


def test_cancellation_fee_picked_up_order_blocked(store):
    result = calculations.calculate_cancellation_fee(_order(store, "ORD-1002"))
    assert result["default_fee_inr"] is None
    assert "return-to-origin" in result["basis"]


def test_cancellation_fee_delivered_order_blocked(store):
    result = calculations.calculate_cancellation_fee(_order(store, "ORD-4001"))
    assert result["default_fee_inr"] is None


def test_cancellation_fee_growth_account_past_window(store):
    result = calculations.calculate_cancellation_fee(_order(store, "ORD-2001"))
    assert result["default_fee_inr"] == 250


# -- Service credit: default SOP only ---------------------------------------

def test_service_credit_eligible_carrier_fault(store):
    result = calculations.calculate_service_credit(_order(store, "ORD-2002"))
    assert result["eligible_under_default_policy"] is True
    assert result["default_credit_inr"] == pytest.approx(240.0)
    assert result["delay_minutes"] > 120


def test_service_credit_not_eligible_when_carrier_not_at_fault(store):
    result = calculations.calculate_service_credit(_order(store, "ORD-1001"))
    assert result["eligible_under_default_policy"] is False


def test_service_credit_cap_applies(store):
    # Synthetic high-value order past threshold: credit caps at INR 500,
    # not 10% of a large shipment fee.
    order = {
        "order_id": "ORD-TEST",
        "pickup_window_end": _order(store, "ORD-2002")["pickup_window_end"],
        "pickup_actual_at": None,
        "carrier_fault": True,
        "customer_fault": False,
        "shipment_fee_inr": 100000,
    }
    result = calculations.calculate_service_credit(order)
    assert result["default_credit_inr"] == 500
    assert result["requires_manager_approval"] is False  # exactly at threshold, not above


def test_service_credit_customer_fault_excluded(store):
    order = dict(_order(store, "ORD-2002"))
    order["customer_fault"] = True
    result = calculations.calculate_service_credit(order)
    assert result["eligible_under_default_policy"] is False
    assert result["default_credit_inr"] == 0
