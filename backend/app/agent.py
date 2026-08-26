"""The two-tier agent. Tier1 (Gemini Flash-Lite) gets doc-search and
structured-lookup tools only. Tier2 gets all 12, and can run on either
provider -- Claude if config.TIER2_PROVIDER="claude" and there's an active
Anthropic balance, Gemini otherwise (the default; a stronger flash model,
not the lite one). routing.py decides which tier a turn gets before either
model is touched; config.py decides which provider tier2 actually calls.

Both loops here are hand-rolled -- not the Anthropic tool runner, not
google-genai's auto function calling. Every call needs the caller's Scope
threaded through it, and the action tools have to stop short of executing.
Simpler to just write the loop than fight a generic wrapper into doing that.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

import anthropic
import groq
from google import genai
from google.genai import errors as genai_errors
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


def _gemini_generate_with_retry(client: genai.Client, *, model: str, contents, config_: "genai_types.GenerateContentConfig"):
    """Retry a few times, short backoff, but ONLY on ServerError (5xx --
    genuinely transient overload, a couple seconds usually clears it).

    Deliberately does NOT retry on 429/RESOURCE_EXHAUSTED: the free tier's
    real reset window is whatever the error reports (seconds to a full
    minute), far longer than a short backoff covers, and retrying anyway
    just burns more of the same per-minute quota and pushes the reset window
    out further -- makes the outage worse, not better. Fail fast instead and
    let the caller decide whether to wait and resend.
    """
    delay = 1.5
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            return client.models.generate_content(model=model, contents=contents, config=config_)
        except genai_errors.ServerError as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(delay)
                delay *= 2
    raise last_exc


def _tool_to_gemini_declaration(tool: dict) -> "genai_types.FunctionDeclaration":
    return genai_types.FunctionDeclaration(
        name=tool["name"],
        description=tool["description"],
        parameters_json_schema=tool["input_schema"],
    )


def _run_gemini_loop(
    ctx: AgentContext,
    scope: Scope,
    conversation: list[dict],
    *,
    api_key: str,
    model: str,
    tools: list[dict],
    system_prompt_template: str,
    tier: str,
) -> AgentResult:
    """Shared loop for both tiers when they're running on Gemini -- only the
    key/model/toolset/prompt differ between tier1 and tier2 here."""
    client = genai.Client(api_key=api_key)
    system_prompt = _format_prompt(system_prompt_template, scope)

    gen_config = genai_types.GenerateContentConfig(
        system_instruction=system_prompt,
        tools=[genai_types.Tool(function_declarations=[_tool_to_gemini_declaration(t) for t in tools])],
        automatic_function_calling=genai_types.AutomaticFunctionCallingConfig(disable=True),
    )

    contents: list[genai_types.Content] = []
    for turn in conversation:
        role = "model" if turn["role"] == "assistant" else "user"
        contents.append(genai_types.Content(role=role, parts=[genai_types.Part.from_text(text=turn["content"])]))

    trace: list[TraceStep] = []
    pending_actions: list[dict] = []

    for _ in range(config.MAX_TOOL_LOOP_ITERATIONS):
        response = _gemini_generate_with_retry(client, model=model, contents=contents, config_=gen_config)
        calls = response.function_calls

        if not calls:
            return AgentResult(reply=response.text or "", trace=trace, pending_actions=pending_actions, tier=tier, model=model)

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

            if isinstance(safe_result, dict) and safe_result.get("status") == "awaiting_confirmation":
                pending_actions.append({**safe_result, "action_type": call.name, "input": tool_input})

            response_parts.append(genai_types.Part.from_function_response(name=call.name, response={"result": safe_result}))

        contents.append(genai_types.Content(role="user", parts=response_parts))

    return AgentResult(
        reply="I reached my tool-call limit for this turn without a final answer -- please rephrase or narrow the question.",
        trace=trace,
        pending_actions=pending_actions,
        tier=tier,
        model=model,
    )


def _groq_generate_with_retry(client: "groq.Groq", **kwargs):
    """Same reasoning as _gemini_generate_with_retry: retry transient 5xx
    with backoff, fail fast on RateLimitError rather than burn more of the
    same per-minute budget chasing it."""
    delay = 1.5
    last_exc: Exception | None = None
    for attempt in range(3):
        try:
            return client.chat.completions.create(**kwargs)
        except groq.InternalServerError as exc:
            last_exc = exc
            if attempt < 2:
                time.sleep(delay)
                delay *= 2
    raise last_exc


def _tool_to_groq_schema(tool: dict) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool["name"],
            "description": tool["description"],
            "parameters": tool["input_schema"],
        },
    }


def _run_groq_loop(
    ctx: AgentContext,
    scope: Scope,
    conversation: list[dict],
    *,
    api_key: str,
    model: str,
    tools: list[dict],
    system_prompt_template: str,
    tier: str,
) -> AgentResult:
    """Groq's chat.completions API is OpenAI-shaped: tool_calls come back on
    the assistant message, and each result goes back as its own
    role="tool" message keyed by tool_call_id -- different wire format from
    both Claude and Gemini, same overall dance."""
    client = groq.Groq(api_key=api_key)
    system_prompt = _format_prompt(system_prompt_template, scope)
    groq_tools = [_tool_to_groq_schema(t) for t in tools]

    messages: list[dict] = [{"role": "system", "content": system_prompt}]
    messages.extend({"role": t["role"], "content": t["content"]} for t in conversation)

    trace: list[TraceStep] = []
    pending_actions: list[dict] = []

    for _ in range(config.MAX_TOOL_LOOP_ITERATIONS):
        response = _groq_generate_with_retry(client, model=model, messages=messages, tools=groq_tools)
        message = response.choices[0].message

        if not message.tool_calls:
            return AgentResult(reply=message.content or "", trace=trace, pending_actions=pending_actions, tier=tier, model=model)

        messages.append(
            {
                "role": "assistant",
                "content": message.content,
                "tool_calls": [
                    {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
                    for tc in message.tool_calls
                ],
            }
        )

        for tc in message.tool_calls:
            try:
                tool_input = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                tool_input = {}
            try:
                result = _dispatch(ctx, scope, tc.function.name, tool_input)
            except Exception as exc:  # noqa: BLE001
                result = {"error": "tool_exception", "message": str(exc)}

            safe_result = to_json_safe(result)
            trace.append(TraceStep(tool=tc.function.name, input=tool_input, result_summary=_summarize(safe_result)))

            if isinstance(safe_result, dict) and safe_result.get("status") == "awaiting_confirmation":
                pending_actions.append({**safe_result, "action_type": tc.function.name, "input": tool_input})

            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(safe_result, default=str)})

    return AgentResult(
        reply="I reached my tool-call limit for this turn without a final answer -- please rephrase or narrow the question.",
        trace=trace,
        pending_actions=pending_actions,
        tier=tier,
        model=model,
    )


def run_agent(ctx: AgentContext, scope: Scope, conversation: list[dict]) -> AgentResult:
    """Classify the latest turn, dispatch to the matching tier's loop.

    Tier1 is always Gemini Flash-Lite. Tier2's provider is
    config.TIER2_PROVIDER: "groq" (default -- highest free-tier rate
    limits), "gemini", or "claude" (needs an active Anthropic balance).
    Every provider loop shares the same _dispatch table, so switching
    provider doesn't change what any tool does, only which model calls it.
    """
    last_user_message = next((t["content"] for t in reversed(conversation) if t["role"] == "user"), "")
    tier = routing.classify_tier(last_user_message)

    if tier == "tier1":
        if not config.GEMINI_API_KEY:
            result = _run_claude_loop(ctx, scope, conversation)
            result.routing_note = "Classified as tier1 but GEMINI_API_KEY is not set -- used tier2 provider instead."
            return result
        return _run_gemini_loop(
            ctx, scope, conversation,
            api_key=config.GEMINI_API_KEY, model=config.GEMINI_MODEL,
            tools=TIER1_TOOLS, system_prompt_template=TIER1_SYSTEM_PROMPT_TEMPLATE, tier="tier1",
        )

    # tier2 -- try the configured provider, fall through to whatever's actually available
    provider = config.TIER2_PROVIDER
    note = ""

    if provider == "claude" and not config.ANTHROPIC_API_KEY:
        note = "TIER2_PROVIDER is 'claude' but ANTHROPIC_API_KEY is unset -- fell back."
        provider = "groq" if config.GROQ_API_KEY else "gemini"
    if provider == "groq" and not config.GROQ_API_KEY:
        note = note or "TIER2_PROVIDER is 'groq' but GROQ_API_KEY is unset -- fell back."
        provider = "gemini" if config.GEMINI_API_KEY_TIER2 else "claude"
    if provider == "gemini" and not config.GEMINI_API_KEY_TIER2:
        note = note or "TIER2_PROVIDER is 'gemini' but no Gemini key is configured -- fell back."
        provider = "claude"

    if provider == "claude":
        result = _run_claude_loop(ctx, scope, conversation)
    elif provider == "groq":
        result = _run_groq_loop(
            ctx, scope, conversation,
            api_key=config.GROQ_API_KEY, model=config.GROQ_MODEL,
            tools=TOOLS, system_prompt_template=TIER2_SYSTEM_PROMPT_TEMPLATE, tier="tier2",
        )
    else:
        result = _run_gemini_loop(
            ctx, scope, conversation,
            api_key=config.GEMINI_API_KEY_TIER2, model=config.GEMINI_TIER2_MODEL,
            tools=TOOLS, system_prompt_template=TIER2_SYSTEM_PROMPT_TEMPLATE, tier="tier2",
        )
    result.routing_note = note
    return result
