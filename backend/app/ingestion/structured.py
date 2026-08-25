"""Loads the ParcelPilot workbook (accounts/orders/tickets/README) into pandas
DataFrames at startup, and exposes scoped query helpers.

Access control lives here, not in the model prompt: every lookup function takes an
explicit `scope` (list of allowed account_ids, or None for unrestricted) and filters
before returning anything. Tool wrappers in app/tools/structured_lookup.py always
pass the caller's real resolved scope, so a request for an out-of-scope account_id
comes back empty/denied no matter what the model asks for.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import pandas as pd

from .. import config


@dataclass
class Store:
    accounts: pd.DataFrame
    orders: pd.DataFrame
    tickets: pd.DataFrame
    snapshot_at: datetime


_DATE_COLUMNS = {
    "orders": [
        "booked_at",
        "pickup_window_start",
        "pickup_window_end",
        "pickup_actual_at",
        "cancellation_requested_at",
    ],
    "tickets": ["created_at", "last_customer_message_at"],
}


def _parse_snapshot(readme_df: pd.DataFrame) -> datetime:
    """Extract 'Dataset snapshot' value like '2026-08-16 11:00 Asia/Kolkata'."""
    row = readme_df[readme_df.iloc[:, 0] == "Dataset snapshot"]
    if row.empty:
        raise ValueError("Could not find 'Dataset snapshot' row in README sheet")
    raw = str(row.iloc[0, 1])
    match = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", raw)
    if not match:
        raise ValueError(f"Unrecognised snapshot format: {raw!r}")
    naive = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M")
    return naive.replace(tzinfo=config.IST)


def load_store(workbook_path=None) -> Store:
    path = workbook_path or config.WORKBOOK_FILE
    sheets = pd.read_excel(path, sheet_name=None)

    readme = sheets["README"]
    snapshot_at = _parse_snapshot(readme)
    config.SNAPSHOT.now = snapshot_at

    accounts = sheets["accounts"]
    orders = sheets["orders"]
    tickets = sheets["tickets"]

    for sheet_name, df in (("orders", orders), ("tickets", tickets)):
        for col in _DATE_COLUMNS[sheet_name]:
            if col in df.columns:
                df[col] = pd.to_datetime(df[col], errors="coerce").dt.tz_localize(
                    config.IST, nonexistent="raise", ambiguous="raise"
                )

    return Store(accounts=accounts, orders=orders, tickets=tickets, snapshot_at=snapshot_at)


# ---------------------------------------------------------------------------
# Scoped read helpers. `scope` is either None (unrestricted) or a list of
# account_ids the caller is allowed to see.
# ---------------------------------------------------------------------------

def _in_scope(account_id: str, scope: Optional[list[str]]) -> bool:
    return scope is None or account_id in scope


def get_account(store: Store, account_id: str, scope: Optional[list[str]]) -> Optional[dict]:
    if not _in_scope(account_id, scope):
        return None
    match = store.accounts[store.accounts["account_id"] == account_id]
    if match.empty:
        return None
    return match.iloc[0].to_dict()


def list_accounts(store: Store, scope: Optional[list[str]]) -> list[dict]:
    df = store.accounts
    if scope is not None:
        df = df[df["account_id"].isin(scope)]
    return df.to_dict(orient="records")


def get_order(store: Store, order_id: str, scope: Optional[list[str]]) -> Optional[dict]:
    match = store.orders[store.orders["order_id"] == order_id]
    if match.empty:
        return None
    row = match.iloc[0].to_dict()
    if not _in_scope(row["account_id"], scope):
        return None
    return row


def list_orders(
    store: Store,
    scope: Optional[list[str]],
    account_id: Optional[str] = None,
    status: Optional[str] = None,
) -> list[dict]:
    df = store.orders
    if account_id:
        if not _in_scope(account_id, scope):
            return []
        df = df[df["account_id"] == account_id]
    elif scope is not None:
        df = df[df["account_id"].isin(scope)]
    if status:
        df = df[df["status"].str.upper() == status.upper()]
    return df.to_dict(orient="records")


def get_ticket(store: Store, ticket_id: str, scope: Optional[list[str]]) -> Optional[dict]:
    match = store.tickets[store.tickets["ticket_id"] == ticket_id]
    if match.empty:
        return None
    row = match.iloc[0].to_dict()
    if not _in_scope(row["account_id"], scope):
        return None
    return row


def list_tickets(
    store: Store,
    scope: Optional[list[str]],
    account_id: Optional[str] = None,
    status: Optional[str] = None,
) -> list[dict]:
    df = store.tickets
    if account_id:
        if not _in_scope(account_id, scope):
            return []
        df = df[df["account_id"] == account_id]
    elif scope is not None:
        df = df[df["account_id"].isin(scope)]
    if status:
        df = df[df["status"].str.lower() == status.lower()]
    return df.to_dict(orient="records")


def contract_file_for_account(store: Store, account_id: str) -> Optional[str]:
    match = store.accounts[store.accounts["account_id"] == account_id]
    if match.empty:
        return None
    val = match.iloc[0].get("contract_file")
    if val is None or (isinstance(val, float) and pd.isna(val)):
        return None
    return str(val)
