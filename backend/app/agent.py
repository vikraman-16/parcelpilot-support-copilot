"""Two-tier tool-calling agent for the internal ParcelPilot support/ops chatbot.

Tier1 (simple, read-only questions) runs on Gemini Flash-Lite with only
document-search and structured-lookup tools. Tier2 (anything needing a
calculation, an action, or reasoning tied to a specific order/ticket/contract)
runs on Claude with the full tool set. routing.classify_tier decides which
tier a turn gets *before* any model is called -- see routing.py for why, and
tools/definitions.py for why tier1's tool set is a strict subset rather than
a trust-the-prompt restriction.

Both loops are manual (not the Anthropic SDK's beta tool runner, not
google-genai's automatic function calling): each tool call needs the caller's
resolved access-control Scope threaded through it, and state-changing tools
must short-circuit into a pending-confirmation record rather than actually
running -- both are easier to guarantee with an explicit dispatch table than
with either SDK's generic typed-tool abstraction.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

import anthropic
from google import genai
from google.genai import types as genai_types

from . import config, routing
from .auth import Scope
from .ingestion import structured
from .jsonsafe import to_json_safe
from .retrieval import DocumentIndex
from .tools import actions, calculations, doc_search, structured_lookup
from .tools.definitions import TIER1_TOOLS, TOOLS

_PRECEDENCE_RULES = """SOURCE PRECEDENCE (highest authority first): a signed customer agreement/contract > the \
current support policy or SOP > current product documentation > historical ticket \
resolutions (context only, may be wrong) > deprecated documents (never authoritative). \
When sources conflict, state which source you relied on and why, briefly. Never base a \
current answer on a document tagged "deprecated". A ticket's `historical_resolution` field \
records what a past agent told a customer -- it is NOT verified policy and may be incorrect; \
do not repeat it without checking current sources first."""

_ACCESS_CONTROL_RULE = """ACCESS CONTROL: structured-data tools are already scoped to what this user is allowed to see \
-- if a tool returns `not_authorised` or `not_found`, tell the user plainly rather than \
guessing at the answer from other context."""

TIER2_SYSTEM_PROMPT_TEMPLATE = f"""You are the internal support/operations copilot for ParcelPilot, a \
B2B logistics platform (tier 2 -- full analysis). You are used by authorised ParcelPilot staff \
(support agents and CSMs) -- never by customers directly.

Current user: {{user_name}} ({{user_title}}, role={{user_role}}).
Reference "now" for all time-based questions: {{snapshot_time}} (Asia/Kolkata). Do not use \
the real wall clock -- always reason from this snapshot time.

{_PRECEDENCE_RULES}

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

{_ACCESS_CONTROL_RULE}

ACTIONS REQUIRE CONFIRMATION: create_escalation, update_ticket, and create_follow_up_task \
never execute immediately -- calling one only stages it and returns \
`awaiting_confirmation`. After calling one, tell the user what you propose to do and that \
you're waiting for them to confirm in the UI. Do not claim an action has been completed \
until you see a `confirmed` result for it in a later tool result.

Be concise and cite the source (document + section, or record id) behind factual claims."""

TIER1_SYSTEM_PROMPT_TEMPLATE = f"""You are a fast, read-only assistant for ParcelPilot's internal \
support/operations copilot (tier 1 of a two-tier system -- simple lookups only). You are used by \
authorised ParcelPilot staff -- never by customers directly.

Current user: {{user_name}} ({{user_title}}, role={{user_role}}).
Reference "now" for all time-based questions: {{snapshot_time}} (Asia/Kolkata).

You only have READ-ONLY tools: document search over policies/SOPs/product docs/contracts, and \
structured lookups for accounts/orders/tickets. You have NO calculation tools and NO action \
tools -- you cannot compute a fee or credit, and you cannot escalate, update, or create anything.

{_PRECEDENCE_RULES}

If the user's question actually requires a fee/credit calculation, taking an action (escalate, \
update a ticket, create a follow-up), or reconciling a specific order against a contract, say so \
plainly and ask them to include the record's ID (e.g. an ORD-... or TKT-... number) or rephrase \
with more detail -- do not guess at a calculation or promise an action you cannot perform.

{_ACCESS_CONTROL_RULE}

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
    tier: str = "tier2"
    model: str = ""
    routing_note: str = ""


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


def _format_prompt(template: str, scope: Scope) -> str:
    return template.format(
        user_name=scope.name,
        user_title=scope.title,
        user_role=scope.role,
        snapshot_time=config.SNAPSHOT.now.isoformat() if config.SNAPSHOT.now else "unknown",
    )


def _run_claude_loop(ctx: AgentContext, scope: Scope, conversation: list[dict]) -> AgentResult:
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    system_prompt = _format_prompt(TIER2_SYSTEM_PROMPT_TEMPLATE, scope)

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
            return AgentResult(reply=final_text, trace=trace, pending_actions=pending_actions, tier="tier2", model=config.CLAUDE_MODEL)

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
        tier="tier2",
        model=config.CLAUDE_MODEL,
    )


def _tool_to_gemini_declaration(tool: dict) -> "genai_types.FunctionDeclaration":
    return genai_types.FunctionDeclaration(
        name=tool["name"],
        description=tool["description"],
        parameters_json_schema=tool["input_schema"],
    )


def _run_gemini_loop(ctx: AgentContext, scope: Scope, conversation: list[dict]) -> AgentResult:
    client = genai.Client(api_key=config.GEMINI_API_KEY)
    system_prompt = _format_prompt(TIER1_SYSTEM_PROMPT_TEMPLATE, scope)

    gen_config = genai_types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=[genai_types.Tool(function_declarations=[_tool_to_gemini_declaration(t) for t in TIER1_TOOLS])],
        automatic_function_calling=genai_types.AutomaticFunctionCallingConfig(disable=True),
    )

    contents: list[genai_types.Content] = []
    for turn in conversation:
        role = "model" if turn["role"] == "assistant" else "user"
        contents.append(genai_types.Content(role=role, parts=[genai_types.Part.from_text(text=turn["content"])]))

    trace: list[TraceStep] = []
    pending_actions: list[dict] = []  # tier1 never proposes actions -- no action tools are offered

    for _ in range(config.MAX_TOOL_LOOP_ITERATIONS):
        response = client.models.generate_content(model=config.GEMINI_MODEL, contents=contents, config=gen_config)
        calls = response.function_calls

        if not calls:
            return AgentResult(reply=response.text or "", trace=trace, pending_actions=pending_actions, tier="tier1", model=config.GEMINI_MODEL)

        contents.append(response.candidates[0].content)

        response_parts = []
        for call in calls:
            tool_input = dict(call.args or {})
            try:
                result = _dispatch(ctx, scope, call.name, tool_input)
            except Exception as exc:  # noqa: BLE001
                result = {"error": "tool_exception", "message": str(exc)}

            safe_result = to_json_safe(result)
            trace.append(TraceStep(tool=call.name, input=tool_input, result_summary=_summarize(safe_result)))
            response_parts.append(genai_types.Part.from_function_response(name=call.name, response={"result": safe_result}))

        contents.append(genai_types.Content(role="user", parts=response_parts))

    return AgentResult(
        reply="I reached my tool-call limit for this turn without a final answer -- please rephrase or narrow the question.",
        trace=trace,
        pending_actions=pending_actions,
        tier="tier1",
        model=config.GEMINI_MODEL,
    )


def run_agent(ctx: AgentContext, scope: Scope, conversation: list[dict]) -> AgentResult:
    """Classify the latest user turn and dispatch to the matching tier's loop.

    Falls back to tier2 if tier1 was selected but no Gemini key is configured,
    so the app still works with only ANTHROPIC_API_KEY set (with a note in
    the result so the UI/demo can be honest about why it didn't use Gemini).
    """
    last_user_message = next((t["content"] for t in reversed(conversation) if t["role"] == "user"), "")
    tier = routing.classify_tier(last_user_message)

    if tier == "tier1" and not config.GEMINI_API_KEY:
        result = _run_claude_loop(ctx, scope, conversation)
        result.routing_note = "Classified as tier1 but GEMINI_API_KEY is not set -- used tier2 (Claude) instead."
        return result

    if tier == "tier1":
        return _run_gemini_loop(ctx, scope, conversation)
    return _run_claude_loop(ctx, scope, conversation)
