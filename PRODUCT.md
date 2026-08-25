# Product Note

## Additional client problem chosen: Proactive Issue Detection

I built the "Signals" tab (`GET /api/signals`, `backend/app/signals.py`) rather than
treating trust/reliability as a separate feature, because the minimum requirements already
force the trust/reliability decisions (source precedence, conflict handling, escalation
thresholds — see ARCHITECTURE.md) as load-bearing parts of the core chatbot; building a
second, standalone "reliability" feature on top would have been mostly redundant with work
already required to pass the minimum bar. Proactive detection, on the other hand, is a
genuinely new capability nothing else in the minimum scope produces.

It surfaces three rule-based signal types over the supplied data, each grounded in a
specific mechanism rather than a vague "anomaly score":

1. **SLA breach/near-breach** on open tickets — severity inferred from ticket text,
   target resolved through the same contract-first precedence as the chat agent. On the
   supplied snapshot this correctly flags TKT-501 (Northstar, P1, contract 15-min target
   already breached at 30 min) and TKT-505 (Axis Labs, P1 security incident, 150 min
   against a 30-min target) — exactly the two tickets SOP v3 section 4 says should be
   escalated immediately.
2. **Known-issue clustering** — tickets whose text matches a current KI from the Product
   Operations Guide, grouped to show whether it's recurring on one account or spreading
   across several. Catches that TKT-502 and the closed TKT-451 are the same KI-208 pattern
   recurring on LumenWorks 5 days apart.
3. **Proactive credit candidates** — orders that are service-credit-eligible under the
   default SOP but have no ticket on that account discussing the delay, i.e. the customer
   hasn't complained yet. Catches ORD-2002 (LumenWorks, carrier-fault delay, ~₹240
   default-policy credit, no matching ticket) — the kind of thing a reactive-only chatbot
   structurally cannot surface, since nobody asked.

## What I'd build next, in priority order

1. **Streaming responses + incremental tool trace.** Right now a chat turn is one
   synchronous request; on a multi-tool-call question the UI is silent until the whole
   turn finishes. Streaming (SSE) would show each tool firing as it happens — closer to
   the "show which tool is being used" requirement's spirit, and it's the biggest
   perceived-latency win for the least product risk.
2. **Real customer-facing mode**, reusing the same tool layer with `account_scope` locked
   to the authenticated customer's single account and the action tools restricted to
   things a customer may request (e.g. no arbitrary `update_ticket`). The access-control
   design already generalizes to this — a customer is just a `Scope` with a one-account
   list — it's mainly UI and a stricter tool allow-list away.
3. **A real confirmation/audit trail**, not a JSONL append. Pending and confirmed actions,
   who confirmed them and when, and a way to see "what did the copilot actually do" per
   ticket/account — needed before this could sit in front of real customer data.
4. **Business-calendar-aware SLA math.** Both the chat agent's calculations and the
   Signals dashboard currently treat "business hours/days" as flat elapsed time; a real
   deployment needs a shared business-calendar utility (weekends, holidays, LumenWorks'
   "no after-hours coverage" clause) used by both.
5. **Feedback loop on wrong answers.** The dataset's own historical tickets (TKT-450,
   TKT-451) show that past agents got the equivalent of this system's job wrong twice.
   Nothing here currently gives support leads a way to flag "the copilot said X and that
   was wrong" so the next version of the system prompt/docs gets corrected — without that,
   there's no mechanism to stop today's wrong answer from becoming tomorrow's bad
   `historical_resolution`.

## What I intentionally left out

- **Embeddings-based retrieval** — BM25 is sufficient and more testable at 6 documents
  (see ARCHITECTURE.md trade-offs).
- **A persistent database** — pandas DataFrames loaded once at startup are enough for a
  dataset this size and keep the demo self-contained; a real deployment would put
  accounts/orders/tickets behind ParcelPilot's actual systems of record instead of a
  static workbook.
- **Real authentication** — the user picker is a mock; wiring it to ParcelPilot's actual
  SSO only changes `auth.py`'s resolution step, everything downstream already expects a
  resolved `Scope`.
- **The customer-facing chatbot** — chose to make the internal one fully solid (all
  minimum requirements + Signals) rather than splitting effort across two half-finished
  surfaces; see roadmap item 2 above for how it would extend the same design.

## Success metric

**Percentage of chat turns resolved without a human correction**, tracked by asking the
requesting agent/CSM a single thumbs-up/down after any turn that didn't end in an
escalation (a turn that already escalated is a correct outcome, not a failure). This is
the metric because the product's entire value proposition is "safe to trust without
double-checking" — PRODUCT problem 2 in the brief — so a raw usage count would reward the
tool being *used* even if support staff quietly re-verify everything themselves, while a
low correction rate is direct evidence they aren't. Escalation rate itself is a useful
secondary metric to watch for the opposite failure mode: escalating so often that the
tool stops being worth asking.
