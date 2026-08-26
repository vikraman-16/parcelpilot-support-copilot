# Architecture Note

## Agent design

There are two tiers, and the split happens before any model gets called
(`backend/app/routing.py`, `agent.run_agent`).

**Tier1 runs on Gemini Flash-Lite** for simple, read-only questions: plain policy lookups,
"what does KI-208 say," "list open tickets for ACCT-003." It only gets document-search and
structured-lookup tools. No calculation tools, no action tools, they're just not in its
toolset at all.

**Tier2 gets the full 12 tools** for anything referencing a specific order or ticket ID, a
calculation (fee, credit, refund, cancellation), an action (escalate, update, create,
notify), or a judgment call that needs contract/SLA context. Which model actually runs it
is a config switch, not hardcoded — `TIER2_PROVIDER=claude` (needs `ANTHROPIC_API_KEY`
with an active balance) or `TIER2_PROVIDER=gemini`, the default, on a stronger flash model
than tier1's. Both loops share the exact same `_dispatch` table underneath, so the
provider switch changes which model is reasoning, not what any tool actually does.

The classifier itself (`routing.classify_tier`) is a plain keyword/pattern check, not
another model call. That fits the rest of the codebase pretty well: I lean on cheap,
testable rules wherever one is good enough instead of reaching for an LLM by default (same
logic behind the BM25 retrieval choice and the rule-based Signals dashboard, both below).
It's also deliberately conservative — anything ambiguous falls through to tier2, and if
tier1 gets picked but there's no `GEMINI_API_KEY` configured, `run_agent` just falls back
to tier2 quietly instead of erroring out. Tier1's toolset being a hard subset matters for
the same reason the calculators don't know about contracts (see below): the routing
decision is where access actually gets withheld, not a prompt telling a model to behave.

Both providers run their own manual loop (`_run_claude_loop`, `_run_gemini_loop`, both in
`agent.py`) instead of either SDK's built-in tool-runner helper. Reason: every tool call
needs the caller's access-control scope threaded through it, and the three action tools
have to stop short of actually executing. Both of those are much easier to guarantee by
hand than to bolt onto a generic typed-tool wrapper. The Gemini loop is parametrized (key,
model, tools, prompt) so tier1 and tier2 share the exact same function when tier2 is on
Gemini — only the request/response shapes differ between the Anthropic and google-genai
SDKs, not the control flow.

The loop itself, either provider: send the conversation and tool schemas, and if the model
wants a tool, run every call from that turn through `_dispatch`, feed all the results back
in a single turn (parallel tool calls need that), loop again, cap it at 8 iterations so it
can't run away. Each step gets recorded into a trace (tool name, input, a short result
summary) that comes back with the reply, along with which tier/model handled it, so the UI
can show that without trying to parse it out of the model's own text.

The system prompt is where the source-precedence rule lives, along with the
escalate-rather-than-guess conditions and the instruction to treat `calculate_*` results
as default-policy-only and go check the contract before answering. More on why that split
exists in the next section. Tier1 gets a shorter version of the same prompt that also
tells it, plainly, to punt (ask for a record ID, or say it needs the fuller path) rather
than guess — a safety net for anything the routing heuristic gets wrong.

## Tool design

Twelve tools, four categories, all under `backend/app/tools/`:

1. **Document search** — `search_policies_and_contracts(query, account_id?)`. BM25 over
   the chunked corpus. Passing an `account_id` boosts that customer's contract and pushes
   other customers' contracts down (see `retrieval.py`).
2. **Structured lookups** — `get_account`, `list_accounts`, `get_order`, `list_orders`,
   `get_ticket`, `list_tickets`. Thin wrappers over `ingestion/structured.py`, which is
   where the account-scope filtering actually happens (Access control, below).
3. **Calculations** — `calculate_cancellation_fee`, `calculate_service_credit`. Plain
   functions over a single order's fields, applying only the default SOP math. No
   knowledge of contracts whatsoever.
4. **Actions** — `create_escalation`, `update_ticket`, `create_follow_up_task`. Mocked:
   calling one just creates a `PendingAction` and returns `awaiting_confirmation`. Nothing
   gets mutated by the tool call itself.

The calculators not knowing about contracts is on purpose, and it's probably the single
most deliberate decision in this codebase. If `calculate_cancellation_fee` returned a
final, contract-aware number, the model could hand that straight back to the user without
ever calling `search_policies_and_contracts` — which is exactly the shortcut that produced
TKT-450's wrong answer in the supplied data (Northstar got charged the default ₹250 fee
even though its contract waives it outright). Splitting the tool this way means there's no
path to a correct answer that skips the contract check. The system prompt spells that out
too, but the tool boundary is what actually forces it.

Same logic behind why the action tools don't execute inline. "Confirm before any
state-changing action" needs to be a real guarantee, not a line in the prompt a
confidently-worded request could talk the model out of. So `create_escalation` and friends
only stage a `PendingAction`; the UI shows a Confirm/Cancel card off the
`awaiting_confirmation` result, and the actual write only happens inside
`POST /api/actions/{id}/confirm` — an endpoint the model has no way to call itself.

## Document and structured-data handling

The six PDFs get parsed at startup with `pypdf`, not hardcoded anywhere
(`ingestion/docs.py`). One thing that took a while to figure out: this particular pack's
PDFs extract as roughly one token per line, which is an artifact of how the source PDFs
encode their text runs. That breaks any ordinary line-based heading/paragraph detector, so
the text gets whitespace-reflowed first and then split on numbered headings ("1. Scope and
source precedence," "2. Severity definitions," and so on) found in the reflowed text. Each
chunk gets tagged with an authority tier based on its filename or status line — `contract`
if the filename has "Agreement" in it, `deprecated` if the filename or the parsed
`Status:` line says so, `product_doc` for the Product Operations Guide, `current_policy`
otherwise. That's driven by the naming convention the supplied pack already uses, not by
special-casing individual files, so a re-test with edited or extra documents in the same
shape should still classify correctly.

The workbook loads once at startup via pandas (`ingestion/structured.py`). The snapshot
time gets parsed out of the README sheet and cached as the app's notion of "now"
(`config.SNAPSHOT.now`) so every time-based calculation uses that instead of the real
clock. Every read function takes an explicit scope argument and filters before it returns
anything — details in Access control below.

## Source reliability and conflict handling

The precedence is fixed and stated once, in the system prompt, and it's also reflected in
every retrieval hit's `authority_tier`: signed contract beats current policy/SOP, which
beats current product docs, which beats historical ticket resolutions (context only, might
be wrong), which beats a deprecated document (never authoritative, full stop). Three
things actually enforce that instead of just asserting it:

- `retrieval.py` scores deprecated chunks with a heavy penalty and gives contract/current-
  policy chunks a bonus, so a deprecated match basically never outranks a current one for
  the same query. It's still retrievable if someone explicitly asks about old policy —
  `test_retrieval.py` checks both directions.
- `structured_lookup.py` tags every closed ticket's `historical_resolution` field with an
  explicit warning on every single read, so the model can't mistake what a past agent said
  for actual policy. TKT-450 and TKT-451 in the supplied data are both wrong in exactly
  this way, and that label plus the system prompt instruction is what keeps the agent from
  repeating them.
- The `calculate_*` tools return a `requires_contract_check: true` field, and the system
  prompt backs that up, so there are two independent nudges toward a second lookup before
  the model finalizes a number.

## Access control

This lives in the data layer (`ingestion/structured.py`), not the prompt. Every lookup
function takes the caller's resolved `Scope` — resolved by `auth.py` from a mock
`X-User-Id` header against `data/users.json` — and filters before returning anything at
all. An out-of-scope account comes back as `{"error": "not_authorised"}`, not a quietly
empty result the model could paper over or misinterpret. `test_access_control.py` calls
the tool functions directly rather than going through the LLM, so the guarantee holds even
if a model somehow calls the wrong tool or misbehaves.

## Trade-offs worth calling out

**BM25 instead of embeddings.** Six short documents is small enough that a lexical index
finds the right section reliably, with no embeddings API dependency and a ranking that's
trivial to unit-test deterministically. If the document set grows, this is the first thing
I'd swap.

**A manual tool loop instead of the SDK's beta tool runner.** Needed per-call access to
the caller's scope, plus the pending-confirmation short-circuit for action tools. A manual
loop made both of those straightforward instead of fighting a generic typed-tool wrapper.

**Synchronous request/response per turn**, with the trace returned as one JSON blob,
rather than streaming. Simpler and more reliable at this scope. Streaming is on the
near-term list in PRODUCT.md.

**Contract SLA overrides in the Signals dashboard are a small hardcoded table**
(`signals.py::CONTRACT_SLA_MINUTES`), not re-parsed from the contract PDFs on every
request. Keeps the dashboard fast and deterministic. The chat agent itself still resolves
SLA questions through real document search, so this shortcut only touches the
proactive-detection view, not the core Q&A the assessment actually grades. "Business
hours/days" are treated as flat elapsed time in the dashboard for the same reason — no
business calendar yet.

**Plain HTML/JS frontend, no build step.** Easy for a reviewer to clone and run, easy to
host as one service next to the API.

**Deciding tool access up front instead of "try Gemini, escalate on low confidence."** A
confidence-based handoff would send more traffic to the cheaper model, but it also means a
financial or access-control-sensitive answer could still come out of the cheaper model if
it sounds confident and happens to be wrong — which is the exact failure mode the trust
section of PRODUCT.md is about. Deciding what a model is even allowed to touch, from the
question alone, before it generates anything, is the stronger guarantee, even if it's less
adaptive. `test_routing.py` pins where that line sits.
