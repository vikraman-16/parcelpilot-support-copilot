# Architecture Note

## Agent design

Two tiers, routed **before** any model is called (`backend/app/routing.py`,
`agent.run_agent`):

- **Tier1 — Gemini Flash-Lite**, for simple, read-only questions (plain policy/doc lookups,
  "what does KI-208 say", "list open tickets for ACCT-003"). Only gets document-search and
  structured-lookup tools — no calculation or action tools exist in its tool set at all.
- **Tier2 — Claude**, for anything referencing a specific order/ticket ID, a calculation
  (fee/credit/refund/cancel), an action (escalate/update/create/notify), or a
  contract/SLA judgment call. Gets the full 12-tool set.

`routing.classify_tier` is a deterministic keyword/pattern heuristic, not an LLM call —
consistent with this codebase's general bias toward cheap, testable rules where one is
good enough (see the BM25 retrieval and rule-based Signals choices below). It's
deliberately conservative: anything ambiguous falls through to tier2, and if tier1 is
selected but no `GEMINI_API_KEY` is configured, `run_agent` transparently falls back to
tier2 rather than failing the request. Tier1's tool set is a hard subset for the same
reason `calculate_*` tools don't know about contracts (see Tool design below) — the
*routing* decision is where correctness-sensitive access gets withheld, not a prompt
instruction either model could ignore.

Both tiers run a **manual** request/execute/loop cycle (`_run_claude_loop`,
`_run_gemini_loop` in `backend/app/agent.py`) rather than either SDK's built-in tool-running
helper, because every tool call needs the caller's resolved access-control `Scope` threaded
through it, and the three action tools must short-circuit into a pending-confirmation
record instead of executing — both are simpler to guarantee explicitly than to fit into a
generic typed-tool abstraction. The two loops share one dispatch table (`_dispatch`) and
tool implementations — only the request/response shapes differ between the Anthropic and
google-genai SDKs.

The loop (either provider): send the conversation + tool schemas → if the model wants a
tool, dispatch every call in the turn through `_dispatch`, feed all results back in one
turn (required for parallel tool calls), loop again (capped at 8 iterations) → return the
first plain-text response. Every step is recorded into a `trace` (`tool`, `input`,
`result_summary`) that the API returns alongside the reply and which tier/model handled the
turn, so the UI can render both without parsing the model's prose.

The system prompt (not the tools) carries the source-precedence rule, the escalate-rather-
than-guess conditions, and the instruction to treat `calculate_*` results as default-SOP-only
and cross-check the account's contract before finalizing an answer — see "Source
reliability and conflict handling" below for why this split exists. Tier1 gets a shorter
variant of the same prompt that additionally tells it plainly to defer (ask for a record ID
or say it needs full analysis) rather than guess, as a safety net for any query the
upstream heuristic misclassifies.

## Tool design

Twelve tools across the three required categories (`backend/app/tools/`):

1. **Document search/retrieval** — `search_policies_and_contracts(query, account_id?)`.
   BM25 over the chunked corpus; passing `account_id` boosts that customer's contract and
   suppresses other customers' contracts (see `retrieval.py`).
2. **Structured-data lookup** — `get_account`, `list_accounts`, `get_order`, `list_orders`,
   `get_ticket`, `list_tickets`. Thin wrappers over `ingestion/structured.py`, which is
   where account-scope filtering actually happens (see Access control below).
3. **Calculation** — `calculate_cancellation_fee`, `calculate_service_credit`. Pure functions
   over one order's fields, applying **only** the default SOP math (no contract knowledge).
4. **State-changing action** — `create_escalation`, `update_ticket`, `create_follow_up_task`.
   Mocked: calling one creates a `PendingAction` and returns `awaiting_confirmation`; it
   never mutates anything itself.

**Why calculations know nothing about contracts:** this is the deliberate seam that forces
the multi-step reasoning the assessment asks for. If `calculate_cancellation_fee` returned
a final, contract-aware answer, the model could return it verbatim without ever touching
`search_policies_and_contracts` — exactly the shortcut that produced TKT-450's wrong answer
in the historical data (Northstar was charged the default ₹250 fee despite its contract's
unconditional waiver). Splitting the tool boundary here means a correct answer is only
reachable by calling both tools and reconciling them, which the system prompt explicitly
instructs.

**Why actions never execute inside the tool call:** "explicit user confirmation before any
state-changing action" needs to be a real guarantee, not a prompt instruction the model
could skip under a confidently-phrased request. `create_escalation` (etc.) only stages a
`PendingAction`; the UI renders a Confirm/Cancel card from the `awaiting_confirmation`
result, and the mutation only happens inside `POST /api/actions/{id}/confirm` — a plain
HTTP endpoint gated on an explicit human click that the model has no path to call itself.

## Document and structured-data handling

**Documents** (`backend/app/ingestion/docs.py`): each of the 6 supplied PDFs is parsed at
startup with `pypdf`, not hardcoded. This pack's PDFs extract as ~one token per line (an
artefact of how they encode text runs), which defeats ordinary line-based
paragraph/heading detection — the text is whitespace-reflowed first, then split into
sections on numbered headings (`1. Scope and source precedence`, `2. Severity
definitions`, ...) found in the reflowed text. Each doc is tagged with an authority tier
from its filename/status line: `contract` (filename contains "Agreement"), `deprecated`
(filename or parsed `Status:` says so), `product_doc` (Product Operations Guide), else
`current_policy`. This is intentionally driven by the same naming convention the supplied
pack already uses, not by hardcoded per-file logic, so a re-test with edited or additional
documents in the same shape still ingests and classifies correctly.

**Structured data** (`backend/app/ingestion/structured.py`): the workbook is loaded once at
startup with pandas; the snapshot time is parsed from the `README` sheet and cached
(`config.SNAPSHOT.now`) as the reference "now" for every time-based calculation instead of
the real wall clock. Every read helper takes an explicit `scope` and filters before
returning anything — see Access control.

## Source reliability and conflict handling

Fixed precedence, stated once in the system prompt and reflected in each retrieval hit's
`authority_tier`: **signed contract > current policy/SOP > current product docs >
historical ticket resolutions (context only, may be wrong) > deprecated (never
authoritative)**. Three concrete mechanisms enforce this rather than just asserting it:

- `retrieval.py` scores deprecated chunks with a heavy penalty (-5) and contract/current-
  policy chunks with a bonus, so a deprecated match essentially never outranks a current
  one for the same query — but is still retrievable if a user explicitly asks about old
  policy (tested in `test_retrieval.py`).
- `structured_lookup.py` labels every closed ticket's `historical_resolution` field with an
  explicit `historical_resolution_warning` on every read, so the model can't mistake a past
  (possibly wrong) agent reply for policy — TKT-450 and TKT-451 in the supplied data are
  both wrong in exactly this way, and this label plus the system prompt's instruction is
  what keeps the agent from repeating them.
- `calculate_*` tools' `requires_contract_check: true` field plus the system prompt jointly
  force a second lookup before the model finalizes a fee/credit answer.

## Access control

Enforced in the data layer (`ingestion/structured.py`), not the prompt: every lookup
function takes the caller's resolved `Scope` (from `auth.py`, itself resolved from a mock
`X-User-Id` header via `data/users.json`) and filters *before* returning anything — an
out-of-scope `account_id` comes back as `{"error": "not_authorised"}`, not a silently
empty or filtered result the model could paper over. `test_access_control.py` exercises
this directly against the tool functions (not just through the LLM), so the guarantee
holds even if the model never calls the right tool or misbehaves.

## Major technical trade-offs

- **BM25 over embeddings.** The corpus is 6 short documents; a lexical index finds the
  right section reliably without an embeddings API dependency or cost, and its ranking is
  simple to unit test deterministically. First thing to swap if the doc set grows.
- **Manual tool loop over the SDK's beta tool runner.** Needed per-call access to the
  caller's `Scope` and the pending-confirmation short-circuit for action tools; a manual
  loop made both straightforward without fighting a generic typed-tool abstraction.
- **Synchronous request/response per chat turn**, with the tool trace returned as one JSON
  payload, instead of token streaming. Simpler and reliable for this scope; streaming is
  listed as a near-term follow-up in PRODUCT.md.
- **Contract SLA overrides for the Signals dashboard are a small structured table**
  (`signals.py::CONTRACT_SLA_MINUTES`), transcribed from the two supplied contracts,
  rather than re-parsed from PDF prose on every request. This keeps the dashboard fast and
  deterministic; the chat agent itself still resolves SLA questions through the real
  document-search path, so this simplification only affects the proactive-detection view,
  not the core Q&A the minimum requirements grade. "Business hours/days" are treated as
  flat elapsed time in the dashboard (no business calendar) for the same reason.
- **Vanilla HTML/JS frontend, no build step.** Trivial to clone-and-run for a reviewer and
  to host as a single service alongside the API.
- **Upfront deterministic routing over a runtime "try cheap, escalate on low confidence"
  handoff.** A confidence-based handoff (let Gemini attempt everything, escalate to Claude
  when it's unsure) would use tier1 for more queries, but it means a financial or
  access-control-sensitive answer could still originate from the cheaper model if it
  sounds confident and is wrong — exactly the failure mode PRODUCT.md's "trust and
  reliability" discussion is about. Deciding tool access *before* generation, from the
  question alone, is a stronger and more testable guarantee at the cost of being less
  adaptive; `test_routing.py` pins the classification boundary.
