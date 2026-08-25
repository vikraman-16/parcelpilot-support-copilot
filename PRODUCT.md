# Product Note

## Which additional problem I picked, and why

I went with Proactive Issue Detection (the Signals tab, `GET /api/signals`,
`backend/app/signals.py`) instead of treating trust/reliability as its own separate
feature. Reasoning: the minimum requirements already force most of the trust/reliability
work to happen anyway (source precedence, conflict handling, escalation thresholds are all
covered in ARCHITECTURE.md), so building a second "reliability" feature on top would
mostly duplicate work I had to do regardless just to clear the bar. Proactive detection is
a genuinely new capability that nothing else in the minimum scope gets you for free.

Three signal types come out of it, each tied to a specific rule rather than some vague
anomaly score:

1. **SLA breach / near-breach** on open tickets. Severity gets inferred from the ticket
   text, and the target is resolved through the same contract-first precedence the chat
   agent uses. On the supplied snapshot it correctly flags TKT-501 (Northstar, P1,
   contract says 15-min target, already at 30 min) and TKT-505 (Axis Labs, P1 security
   incident, 150 min against a 30-min target) — which happen to be exactly the two tickets
   SOP v3 section 4 says should be escalated right away.
2. **Known-issue clustering.** Tickets whose text matches a current KI from the Product
   Operations Guide, grouped so you can tell whether it's recurring on one account or
   spreading across several. It catches that TKT-502 and the closed TKT-451 are the same
   KI-208 pattern showing up on LumenWorks five days apart.
3. **Proactive credit candidates.** Orders that are service-credit-eligible under the
   default SOP but have no ticket on that account mentioning the delay — meaning the
   customer hasn't complained yet. Catches ORD-2002 (LumenWorks, carrier-fault delay,
   roughly ₹240 owed under default policy, no matching ticket at all). This is the kind of
   thing a purely reactive chatbot can't surface by definition, since nobody asked it
   anything.

## What I'd build next, roughly in order

1. **Streaming, plus the tool trace showing up incrementally.** Right now a chat turn is
   one request/response pair, so on a question that needs several tool calls the UI just
   sits there until the whole thing finishes. Streaming would show each tool firing as it
   happens, which is closer to the spirit of "show which tool is being used," and it's
   probably the single biggest perceived-speed win for the least amount of risk.
2. **An actual customer-facing mode.** The access-control design already generalizes to
   it — a customer is just a `Scope` with one account in it — so this is mostly a UI
   surface and a stricter action-tool allowlist away (no letting a customer call
   `update_ticket` arbitrarily, for instance), not a rebuild.
3. **A real audit trail for actions**, not an append-only JSONL file. Who confirmed what,
   when, and a way to look up "what has the copilot actually done" per ticket or account.
   Table stakes before this could sit anywhere near real customer data.
4. **Business-calendar-aware SLA math.** Both the agent's calculations and the Signals
   dashboard currently treat "business hours/days" as flat elapsed time. A real deployment
   needs one shared business-calendar utility — weekends, holidays, LumenWorks' no-
   after-hours clause — used by both.
5. **A feedback loop for wrong answers.** The dataset's own history shows two tickets
   where a past agent got the equivalent of this system's job wrong (TKT-450, TKT-451).
   There's currently no way for a support lead to flag "the copilot said X and that was
   wrong" so the prompt or docs get corrected. Without that, there's nothing stopping
   today's mistake from becoming tomorrow's bad `historical_resolution`.

## What I left out on purpose

- **Embeddings-based retrieval.** BM25 does the job at six documents and is easier to
  test — see the trade-offs section in ARCHITECTURE.md.
- **A real database.** Loading pandas DataFrames once at startup is enough for a dataset
  this size and keeps the whole thing self-contained. A production version would sit
  behind ParcelPilot's actual systems of record instead of a static spreadsheet.
- **Real authentication.** The user picker is a stand-in. Wiring it to actual SSO only
  touches `auth.py`'s resolution step — everything downstream already just expects a
  resolved `Scope` and doesn't care where it came from.
- **The customer-facing chatbot itself.** I'd rather ship the internal one fully solid
  (every minimum requirement, plus Signals) than split effort across two half-finished
  surfaces. Item 2 above is how it'd extend the same design if I kept going.

## The metric I'd actually watch

**Share of chat turns that get resolved without a human correction.** Concretely: ask the
agent or CSM for a quick thumbs-up/down after any turn that didn't end in an escalation (a
turn that escalates is already the correct outcome, not a miss). I picked this over raw
usage numbers because the whole pitch of this product is "safe to trust without
double-checking" — that's the trust-and-reliability problem straight from the brief — and
a usage count would reward the tool being *opened* even if staff quietly re-verify
everything by hand anyway. A low correction rate is the only thing that actually tells you
they've stopped doing that. I'd also keep an eye on the escalation rate itself, since the
opposite failure mode — escalating so much that asking it stops being worth the trouble —
is just as real.
