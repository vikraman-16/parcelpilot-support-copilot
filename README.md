# ParcelPilot Support Copilot

An internal support/operations chatbot for ParcelPilot (CalQuity AI Engineer assessment).
Built for authorised ParcelPilot staff (support agents and CSMs) to answer questions by
reasoning over policies, SOPs, customer contracts, and structured account/order/ticket
data — with tool-calling, enforced access control, confirmable actions, and a proactive
"Signals" view. See [ARCHITECTURE.md](ARCHITECTURE.md) for design and
[PRODUCT.md](PRODUCT.md) for product decisions and roadmap.

## Setup

Requires Python 3.11+, an [Anthropic API key](https://console.anthropic.com/), and (for
tier1 routing) a [Gemini API key](https://aistudio.google.com/apikey) — see "Two-tier
routing" below. The app still runs with only `ANTHROPIC_API_KEY` set; it just sends every
turn to Claude instead of splitting simple queries off to Gemini.

```bash
cd parcelpilot-support-copilot
pip install -r requirements.txt
cp .env.example .env
# edit .env and set ANTHROPIC_API_KEY=sk-ant-... (and optionally GEMINI_API_KEY=...)
```

## Run

```bash
uvicorn backend.app.main:app --reload --port 8000
```

Open http://localhost:8000 — pick a mock user from the dropdown (top right) to switch
between a full-access support agent and account-scoped CSMs, then use the **Chat** tab
to ask questions or the **Signals** tab for the proactive-issue view.

The data pack (policies, contracts, and `ParcelPilot_Assessment_Data.xlsx`) is loaded at
startup from `data/source_pack/` — swap in a different pack with the same file-naming
shape (e.g. `NN_Description.pdf`, an `Agreement`/`DEPRECATED` marker in the filename,
same workbook sheet names) and it will ingest without code changes.

## Test

```bash
pytest backend/tests -v
```

Covers default-SOP calculations (cancellation fee, service credit) against the supplied
orders, access-control scoping (a CSM cannot read another CSM's account/order/ticket),
and retrieval ranking (current policy beats deprecated, a customer's own contract is
boosted and other customers' contracts are suppressed).

## Docker

```bash
docker build -t parcelpilot-copilot .
docker run -p 8000:8000 --env-file .env parcelpilot-copilot
```

## Project layout

```
data/source_pack/     the 7 supplied files, loaded at runtime (not hardcoded)
data/users.json        mock identities for the user picker (role + account scope)
backend/app/           FastAPI app, ingestion, retrieval, tools, agent loop, signals
backend/tests/          pytest suite
frontend/                vanilla HTML/JS/CSS chat UI + Signals dashboard, no build step
```

## Two-tier routing

Every chat turn is classified *before* any model is called (`backend/app/routing.py`):
simple, read-only questions ("what's the P1 SLA for Enterprise?") route to **Gemini
Flash-Lite** with read-only tools only; anything touching a specific order/ticket, a
calculation, an action, or a contract judgment call routes to **Claude** with the full
tool set. The chat UI shows a `tier1`/`tier2` badge with the model used on every reply. See
[ARCHITECTURE.md](ARCHITECTURE.md) for the full rationale and trade-offs.

## Mock users

| User | Role | Account scope |
|---|---|---|
| Rohit Sharma / Maya Iyer | agent | all accounts |
| Priya Mehta | csm | ACCT-001 (Northstar), ACCT-004 (Axis Labs) |
| Arjun Rao | csm | ACCT-002 (LumenWorks) |
| Neha Kapoor | csm | ACCT-003 (Beacon Retail) |

Switch users from the picker to see access control enforced live — e.g. ask Arjun Rao
about ACCT-001 and the tool layer refuses it regardless of what's asked.
