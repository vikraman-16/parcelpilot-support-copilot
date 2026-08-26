# ParcelPilot Support Copilot

CalQuity AI Engineer assessment submission. It's an internal chatbot for ParcelPilot's
support/ops team: agents and CSMs can ask about accounts, orders, and tickets, and the
bot reasons over policies, SOPs, and customer contracts to answer, with tool-calling,
access control, and confirmation gates on anything that changes data. There's also a
proactive "Signals" tab that flags SLA breaches and other issues without being asked.

**Live:** https://parcelpilot-support-copilot-lki5.onrender.com (free tier, spins down
after 15 min idle — first request after a while can take 30-60s to wake back up)

Design write-up is in [ARCHITECTURE.md](ARCHITECTURE.md). Product reasoning (what I chose
to build beyond the minimum, what I skipped, why) is in [PRODUCT.md](PRODUCT.md).

## Setup

You'll need Python 3.11+ and a [Gemini API key](https://aistudio.google.com/apikey) —
both tiers run on Gemini by default (see "Two-tier routing" below). An
[Anthropic API key](https://console.anthropic.com/) is optional, only needed if you set
`TIER2_PROVIDER=claude` and have an active balance.

```bash
cd parcelpilot-support-copilot
pip install -r requirements.txt
cp .env.example .env
# now edit .env: ANTHROPIC_API_KEY=sk-ant-... (and GEMINI_API_KEY=... if you have one)
```

## Run

```bash
uvicorn backend.app.main:app --reload --port 8000
```

Then open http://localhost:8000. There's a user picker top-right — switch between a
full-access support agent and account-scoped CSMs to see the difference. Chat tab for
questions, Signals tab for the proactive view.

The document pack and spreadsheet load fresh from `data/source_pack/` on every startup —
nothing about Northstar or LumenWorks is hardcoded. Swap in a differently-named pack that
follows the same shape (numbered PDF filenames, an `Agreement`/`DEPRECATED` marker
somewhere in the name, same workbook sheet names) and it'll still ingest correctly.

## Test

```bash
pytest backend/tests -v
```

31 tests, no API key needed. They cover the fee/credit math against the supplied orders,
that a CSM genuinely can't read another CSM's data (not just "the model didn't ask"), and
that retrieval ranks a current policy above a deprecated one and boosts the right
customer's contract.

## Docker

```bash
docker build -t parcelpilot-copilot .
docker run -p 8000:8000 --env-file .env parcelpilot-copilot
```

A `render.yaml` blueprint is also in the repo root if you want to deploy to Render.

## Project layout

```
data/source_pack/     the 7 supplied files — read at runtime, never hardcoded
data/users.json        mock identities for the picker (role + which accounts they own)
backend/app/           FastAPI app: ingestion, retrieval, tools, the agent loop, signals
backend/tests/          pytest suite
frontend/                plain HTML/JS/CSS — chat + Signals dashboard, no build step
```

## Two-tier routing

Every message gets classified before any model runs (`backend/app/routing.py`). Plain
lookups like "what's the P1 SLA for Enterprise?" go to tier1 (Gemini Flash-Lite), which
only has read-only tools. Anything that touches a specific order/ticket, does a
calculation, takes an action, or needs a contract judgment call goes to tier2 with the
full toolset. Each reply in the UI is tagged with which tier and model actually answered
it. Full reasoning for why it's split this way (rather than, say, letting tier1 try
everything and escalate on low confidence) is in ARCHITECTURE.md.

Tier2's provider is a config switch, not hardcoded: `TIER2_PROVIDER=gemini` (the default,
and what's deployed) or `TIER2_PROVIDER=claude` if `ANTHROPIC_API_KEY` has an active
balance. Both loops share the same tool dispatch table, so switching provider changes
nothing about what a tool does — only which model is calling it. Gemini's free tier caps
requests per minute per model (currently 20/min on `gemini-3.5-flash`), and one tier2 turn
can use several calls in a row — fine for normal back-and-forth use, but don't fire off a
burst of complex questions within a few seconds of each other.

## Mock users

| User | Role | Can see |
|---|---|---|
| Rohit Sharma / Maya Iyer | agent | everything |
| Priya Mehta | csm | ACCT-001 (Northstar), ACCT-004 (Axis Labs) |
| Arjun Rao | csm | ACCT-002 (LumenWorks) |
| Neha Kapoor | csm | ACCT-003 (Beacon Retail) |

Log in as Arjun Rao and ask about Northstar — the tool layer refuses it no matter how the
question is phrased. That's the access-control guarantee actually working, not just a
prompt telling the model to be polite about it.
