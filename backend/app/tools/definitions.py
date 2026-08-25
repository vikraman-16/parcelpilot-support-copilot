"""Tool JSON schemas, shared between the Claude (Anthropic) and Gemini
(google-genai) loops in agent.py -- both accept a plain JSON-Schema
`input_schema`/`parameters_json_schema`, so one definition list serves both
providers. Kept separate from dispatch/execution logic so the contract each
model sees is easy to review on its own.

TOOLS is the full set (tier2 / Claude). TIER1_TOOLS is the read-only subset
offered to tier1 / Gemini -- see routing.py for why calculation and action
tools are withheld there rather than relied upon to go unused.
"""

TOOLS = [
    # --- Category 1: document search/retrieval -----------------------------
    {
        "name": "search_policies_and_contracts",
        "description": (
            "Search ParcelPilot's policies, SOPs, product documentation, and signed "
            "customer agreements. Each result is tagged with an authority_tier "
            "(contract > current_policy > product_doc > deprecated) and a status. "
            "Pass account_id whenever the question concerns a specific customer so "
            "their contract is checked and boosted in the results."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to search for, e.g. 'cancellation fee BOOKED order'."},
                "account_id": {"type": "string", "description": "Optional account id (e.g. ACCT-001) to prioritise that customer's contract."},
            },
            "required": ["query"],
        },
    },
    # --- Category 2: structured-data lookup ---------------------------------
    {
        "name": "get_account",
        "description": "Fetch one account's plan, CSM, contract file, and status by account_id.",
        "input_schema": {
            "type": "object",
            "properties": {"account_id": {"type": "string"}},
            "required": ["account_id"],
        },
    },
    {
        "name": "list_accounts",
        "description": "List accounts visible to the current user (scoped to their role).",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "get_order",
        "description": "Fetch one order's full details (status, carrier, timings, fault flags, fee) by order_id.",
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "list_orders",
        "description": "List orders, optionally filtered by account_id and/or status (DRAFT, BOOKED, PICKED_UP, DELIVERED).",
        "input_schema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "status": {"type": "string"},
            },
        },
    },
    {
        "name": "get_ticket",
        "description": "Fetch one support ticket by ticket_id. Closed tickets may include historical_resolution, which is unverified context only.",
        "input_schema": {
            "type": "object",
            "properties": {"ticket_id": {"type": "string"}},
            "required": ["ticket_id"],
        },
    },
    {
        "name": "list_tickets",
        "description": "List tickets, optionally filtered by account_id and/or status (open, closed).",
        "input_schema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "status": {"type": "string"},
            },
        },
    },
    # --- Category 2b: calculation --------------------------------------------
    {
        "name": "calculate_cancellation_fee",
        "description": (
            "Compute the DEFAULT cancellation fee for an order under the standard SOP "
            "only (no contract overrides applied). Always cross-check "
            "search_policies_and_contracts for that account's contract before quoting "
            "a final fee to the user -- the default result may be overridden."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
    {
        "name": "calculate_service_credit",
        "description": (
            "Compute DEFAULT failed-pickup service-credit eligibility and amount for an "
            "order under the standard SOP only (no contract overrides applied). Always "
            "cross-check search_policies_and_contracts for that account's contract -- "
            "the threshold and amount may be overridden."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"order_id": {"type": "string"}},
            "required": ["order_id"],
        },
    },
    # --- Category 3: state-changing actions (require confirmation) ---------
    {
        "name": "create_escalation",
        "description": (
            "Propose escalating a ticket to a human. Does NOT execute immediately -- it "
            "creates a pending action that the UI will ask the user to confirm. Use this "
            "for P1 incidents, SLA breaches, unsupported exceptions, or anything needing "
            "human judgment."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "string"},
                "reason": {"type": "string"},
                "urgency": {"type": "string", "enum": ["P1", "P2", "P3"]},
            },
            "required": ["ticket_id", "reason", "urgency"],
        },
    },
    {
        "name": "update_ticket",
        "description": "Propose updating a ticket's status and adding a note. Does NOT execute immediately -- requires user confirmation.",
        "input_schema": {
            "type": "object",
            "properties": {
                "ticket_id": {"type": "string"},
                "new_status": {"type": "string"},
                "note": {"type": "string"},
            },
            "required": ["ticket_id", "new_status", "note"],
        },
    },
    {
        "name": "create_follow_up_task",
        "description": "Propose a follow-up task for an account (e.g. verify credit application, confirm carrier fault). Does NOT execute immediately -- requires user confirmation.",
        "input_schema": {
            "type": "object",
            "properties": {
                "account_id": {"type": "string"},
                "description": {"type": "string"},
                "due_note": {"type": "string", "description": "e.g. 'within 1 business day'"},
            },
            "required": ["account_id", "description", "due_note"],
        },
    },
]

# Read-only subset for tier1 (Gemini): document search + structured lookups
# only. No calculate_* or action tools -- a tier1 turn simply cannot reach
# them, regardless of what the model decides to try.
_TIER1_TOOL_NAMES = {
    "search_policies_and_contracts",
    "get_account",
    "list_accounts",
    "get_order",
    "list_orders",
    "get_ticket",
    "list_tickets",
}
TIER1_TOOLS = [t for t in TOOLS if t["name"] in _TIER1_TOOL_NAMES]
