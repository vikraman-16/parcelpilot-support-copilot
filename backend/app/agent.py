"""Claude tool-calling loop for the internal ParcelPilot support/ops chatbot.

Manual loop (not the SDK's beta tool runner): each tool call needs the caller's
resolved access-control Scope threaded through it, and state-changing tools
must short-circuit into a pending-confirmation record rather than actually
running -- both are easier to guarantee with an explicit dispatch table than
with decorator-based typed tools.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import anthropic

from . import config
from .auth import Scope
from .ingestion import structured
from .jsonsafe import to_json_safe
from .retrieval import DocumentIndex
from .tools import actions, calculations, doc_search, structured_lookup
from .tools.definitions import TOOLS

SYSTEM_PROMPT_TEMPLATE = """You are the internal support/operations copilot for ParcelPilot, a \
B2B logistics platform. You are used by authorised ParcelPilot staff (support agents and \
CSMs) -- never by customers directly.

Current user: {user_name} ({user_title}, role={user_role}).
Reference "now" for all time-based questions: {snapshot_time} (Asia/Kolkata). Do not use \
the real wall clock -- always reason from this snapshot time.

SOURCE PRECEDENCE (highest authority first): a signed customer agreement/contract > the \
current support policy or SOP > current product documentation > historical ticket \
resolutions (context only, may be wrong) > deprecated documents (never authoritative). \
When sources conflict, state which source you relied on and why, briefly. Never base a \
current answer on a document tagged "deprecated". A ticket's `historical_resolution` field \
records what a past agent told a customer -- it is NOT verified policy and may be incorrect; \
do not repeat it without checking current sources first.

CALCULATION TOOLS: calculate_cancellation_fee and calculate_service_credit only apply the \
DEFAULT SOP math. They know nothing about contract overrides. Before giving a final answer \
about a fee or credit, always also call search_policies_and_contracts with the order's \
account_id to check whether that customer's contract overrides the default -- then reconcile \
the two explicitly.

ESCALATION: use create_escalation (after user confirmation) rather than guessing when: a \
service credit exceeds INR 1,000 (requires manager approval per the SOP), carrier fault or \
customer fault is unknown/unverified, the request needs human judgment or an exception the \
tools don't support, or a P1 response-time target is already breached. Say so plainly rather \
than hiding uncertainty.

ACCESS CONTROL: structured-data tools are already scoped to what this user is allowed to see \
-- if a tool returns `not_authorised` or `not_found`, tell the user plainly rather than \
guessing at the answer from other context.

ACTIONS REQUIRE CONFIRMATION: create_escalation, update_ticket, and create_follow_up_task \
never execute immediately -- calling one only stages it and returns \
`awaiting_confirmation`. After calling one, tell the user what you propose to do and that \
you're waiting for them to confirm in the UI. Do not claim an action has been completed \
until you see a `confirmed` result for it in a later tool result.

Be concise and cite the source (document + section, or record id) behind factual claims."""


@dataclass
class AgentContext:
    store: structured.Store
    index: DocumentIndex
    action_store: actions.ActionStore


@dataclass
class TraceStep:
    tool: str
    input: dict
    result_summary: str


@dataclass
class AgentResult:
    reply: str
    trace: list[TraceStep] = field(default_factory=list)
    pending_actions: list[dict] = field(default_factory=list)


def _summarize(result: Any, limit: int = 220) -> str:
    text = json.dumps(result, default=str)
    return text if len(text) <= limit else text[:limit] + "..."


def _dispatch(ctx: AgentContext, scope: Scope, name: str, tool_input: dict) -> Any:
    store, index, action_store = ctx.store, ctx.index, ctx.action_store

    if name == "search_policies_and_contracts":
        return doc_search.search_policies_and_contracts(
            index, query=tool_input["query"], account_id=tool_input.get("account_id")
        )
    if name == "get_account":
        return structured_lookup.get_account(store, scope, tool_input["account_id"])
    if name == "list_accounts":
        return structured_lookup.list_accounts(store, scope)
    if name == "get_order":
        return structured_lookup.get_order(store, scope, tool_input["order_id"])
    if name == "list_orders":
        return structured_lookup.list_orders(
            store, scope, account_id=tool_input.get("account_id"), status=tool_input.get("status")
        )
    if name == "get_ticket":
        return structured_lookup.get_ticket(store, scope, tool_input["ticket_id"])
    if name == "list_tickets":
        return structured_lookup.list_tickets(
            store, scope, account_id=tool_input.get("account_id"), status=tool_input.get("status")
        )
    if name == "calculate_cancellation_fee":
        order = structured_lookup.get_order(store, scope, tool_input["order_id"])
        if "error" in order:
            return order
        return calculations.calculate_cancellation_fee(order)
    if name == "calculate_service_credit":
        order = structured_lookup.get_order(store, scope, tool_input["order_id"])
        if "error" in order:
            return order
        return calculations.calculate_service_credit(order)
    if name == "create_escalation":
        ticket = structured_lookup.get_ticket(store, scope, tool_input["ticket_id"])
        if "error" in ticket:
            return ticket
        return actions.propose_create_escalation(
            action_store, scope,
            ticket_id=tool_input["ticket_id"], reason=tool_input["reason"], urgency=tool_input["urgency"],
        )
    if name == "update_ticket":
        ticket = structured_lookup.get_ticket(store, scope, tool_input["ticket_id"])
        if "error" in ticket:
            return ticket
        return actions.propose_update_ticket(
            action_store, scope,
            ticket_id=tool_input["ticket_id"], new_status=tool_input["new_status"], note=tool_input["note"],
        )
    if name == "create_follow_up_task":
        account = structured_lookup.get_account(store, scope, tool_input["account_id"])
        if "error" in account:
            return account
        return actions.propose_create_follow_up_task(
            action_store, scope,
            account_id=tool_input["account_id"], description=tool_input["description"], due_note=tool_input["due_note"],
        )

    return {"error": "unknown_tool", "tool": name}


def run_agent(ctx: AgentContext, scope: Scope, conversation: list[dict]) -> AgentResult:
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    system_prompt = SYSTEM_PROMPT_TEMPLATE.format(
        user_name=scope.name,
        user_title=scope.title,
        user_role=scope.role,
        snapshot_time=config.SNAPSHOT.now.isoformat() if config.SNAPSHOT.now else "unknown",
    )

    messages = list(conversation)
    trace: list[TraceStep] = []
    pending_actions: list[dict] = []

    for _ in range(config.MAX_TOOL_LOOP_ITERATIONS):
        response = client.messages.create(
            model=config.CLAUDE_MODEL,
            max_tokens=4096,
            system=system_prompt,
            tools=TOOLS,
            messages=messages,
        )

        if response.stop_reason != "tool_use":
            final_text = "".join(b.text for b in response.content if b.type == "text")
            return AgentResult(reply=final_text, trace=trace, pending_actions=pending_actions)

        messages.append({"role": "assistant", "content": response.content})

        tool_results = []
        for block in response.content:
            if block.type != "tool_use":
                continue
            try:
                result = _dispatch(ctx, scope, block.name, block.input)
                is_error = isinstance(result, dict) and result.get("error") is not None
            except Exception as exc:  # noqa: BLE001 -- surface any tool bug to the model as an error result
                result = {"error": "tool_exception", "message": str(exc)}
                is_error = True

            safe_result = to_json_safe(result)
            trace.append(TraceStep(tool=block.name, input=block.input, result_summary=_summarize(safe_result)))

            if isinstance(safe_result, dict) and safe_result.get("status") == "awaiting_confirmation":
                pending_actions.append({**safe_result, "action_type": block.name, "input": block.input})

            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(safe_result, default=str),
                    "is_error": is_error,
                }
            )

        messages.append({"role": "user", "content": tool_results})

    return AgentResult(
        reply="I reached my tool-call limit for this turn without a final answer -- please rephrase or narrow the question.",
        trace=trace,
        pending_actions=pending_actions,
    )
