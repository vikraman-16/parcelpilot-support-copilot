"""Deterministic calculations against a single order, using ONLY the default
Cancellation & Service Credit SOP (03_Cancellation_and_Service_Credit_SOP_v4).

These functions deliberately know nothing about customer-specific contract
overrides (e.g. Northstar's fee waiver, LumenWorks' replaced credit clause).
That's intentional: the agent is expected to call
`search_policies_and_contracts` for the order's account and reconcile the
default math here against any override before answering. Splitting the tool
boundary this way is what forces the multi-step reasoning the assessment asks
for, instead of baking the whole decision into one opaque function.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

import pandas as pd

from .. import config

DEFAULT_NO_FEE_WINDOW_MINUTES = 30
DEFAULT_CANCELLATION_FEE_INR = 250

DEFAULT_CREDIT_DELAY_THRESHOLD_MINUTES = 120
DEFAULT_CREDIT_CAP_INR = 500
DEFAULT_CREDIT_PERCENT = 0.10
MANAGER_APPROVAL_THRESHOLD_INR = 1000


def _now() -> datetime:
    if config.SNAPSHOT.now is None:
        raise RuntimeError("Dataset snapshot time not loaded yet")
    return config.SNAPSHOT.now


def calculate_cancellation_fee(order: dict) -> dict:
    status = order.get("status")
    booked_at = order.get("booked_at")
    raw_requested_at = order.get("cancellation_requested_at")
    requested_at = _now() if raw_requested_at is None or pd.isna(raw_requested_at) else raw_requested_at

    if status == "DRAFT":
        return {
            "order_id": order["order_id"],
            "default_fee_inr": 0,
            "basis": "DRAFT orders may be cancelled with no fee (SOP v4 section 1).",
            "requires_contract_check": False,
        }

    if status == "BOOKED":
        minutes_since_booking = (requested_at - booked_at).total_seconds() / 60.0
        if minutes_since_booking <= DEFAULT_NO_FEE_WINDOW_MINUTES:
            fee = 0
            basis = (
                f"Cancellation requested {minutes_since_booking:.0f} min after booking, "
                f"within the {DEFAULT_NO_FEE_WINDOW_MINUTES}-min no-fee window (SOP v4 section 1)."
            )
        else:
            fee = DEFAULT_CANCELLATION_FEE_INR
            basis = (
                f"Cancellation requested {minutes_since_booking:.0f} min after booking, "
                f"past the {DEFAULT_NO_FEE_WINDOW_MINUTES}-min window, so the default "
                f"INR {DEFAULT_CANCELLATION_FEE_INR} fee applies under SOP v4 section 1 "
                "UNLESS a customer agreement explicitly waives it -- check the customer's "
                "contract before quoting this to them."
            )
        return {
            "order_id": order["order_id"],
            "default_fee_inr": fee,
            "basis": basis,
            "requires_contract_check": True,
        }

    if status == "PICKED_UP":
        return {
            "order_id": order["order_id"],
            "default_fee_inr": None,
            "basis": (
                "Order has already been PICKED_UP. SOP v4 section 1: do not cancel; use the "
                "return-to-origin workflow instead."
            ),
            "requires_contract_check": True,
        }

    if status == "DELIVERED":
        return {
            "order_id": order["order_id"],
            "default_fee_inr": None,
            "basis": "Order is DELIVERED and cannot be cancelled (SOP v4 section 1).",
            "requires_contract_check": False,
        }

    return {
        "order_id": order["order_id"],
        "default_fee_inr": None,
        "basis": f"Unrecognised order status {status!r}; escalate for manual review.",
        "requires_contract_check": True,
    }


def calculate_service_credit(order: dict) -> dict:
    pickup_window_end = order.get("pickup_window_end")
    pickup_actual_at = order.get("pickup_actual_at")
    carrier_fault = bool(order.get("carrier_fault"))
    customer_fault = bool(order.get("customer_fault"))
    shipment_fee = float(order.get("shipment_fee_inr") or 0)

    reference_time = _now() if pickup_actual_at is None or pd.isna(pickup_actual_at) else pickup_actual_at
    delay_minutes = max(0.0, (reference_time - pickup_window_end).total_seconds() / 60.0)

    if customer_fault:
        return {
            "order_id": order["order_id"],
            "eligible_under_default_policy": False,
            "delay_minutes": round(delay_minutes, 1),
            "default_credit_inr": 0,
            "basis": "Customer-caused issue recorded on this order; not eligible under SOP v4 section 2.",
            "requires_contract_check": True,
        }

    if not carrier_fault:
        return {
            "order_id": order["order_id"],
            "eligible_under_default_policy": False,
            "delay_minutes": round(delay_minutes, 1),
            "default_credit_inr": 0,
            "basis": (
                "This order is not recorded as a carrier-fault delay. SOP v4 section 3: do not "
                "promise a credit when carrier fault is unknown or absent -- verify before answering."
            ),
            "requires_contract_check": True,
        }

    if delay_minutes <= DEFAULT_CREDIT_DELAY_THRESHOLD_MINUTES:
        return {
            "order_id": order["order_id"],
            "eligible_under_default_policy": False,
            "delay_minutes": round(delay_minutes, 1),
            "default_credit_inr": 0,
            "basis": (
                f"Delay is {delay_minutes:.0f} min, at or under the default "
                f"{DEFAULT_CREDIT_DELAY_THRESHOLD_MINUTES}-min threshold (SOP v4 section 2). "
                "Check the customer's contract -- some agreements use a different threshold."
            ),
            "requires_contract_check": True,
        }

    credit = min(DEFAULT_CREDIT_CAP_INR, round(shipment_fee * DEFAULT_CREDIT_PERCENT, 2))
    basis = (
        f"Delay is {delay_minutes:.0f} min, past the default "
        f"{DEFAULT_CREDIT_DELAY_THRESHOLD_MINUTES}-min threshold, carrier is at fault and customer "
        f"is not at fault -> default credit is the lower of INR {DEFAULT_CREDIT_CAP_INR} or "
        f"{DEFAULT_CREDIT_PERCENT * 100:.0f}% of the INR {shipment_fee:.0f} shipment fee "
        f"(SOP v4 section 2) = INR {credit:.0f}. Check the customer's contract -- some agreements "
        "replace this amount and/or threshold entirely."
    )
    return {
        "order_id": order["order_id"],
        "eligible_under_default_policy": True,
        "delay_minutes": round(delay_minutes, 1),
        "default_credit_inr": credit,
        "basis": basis,
        "requires_contract_check": True,
        "requires_manager_approval": credit > MANAGER_APPROVAL_THRESHOLD_INR,
    }
