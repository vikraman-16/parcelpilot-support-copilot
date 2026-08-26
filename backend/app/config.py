"""Paths, model settings, and the frozen "now".

Snapshot time gets read out of the workbook's README sheet at load
(ingestion/structured.py) and cached here. Everything time-based uses this
instead of the real clock -- the assessment wants the dataset snapshot
treated as "now", not whenever the server happens to run.
"""
from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
SOURCE_PACK_DIR = DATA_DIR / "source_pack"
USERS_FILE = DATA_DIR / "users.json"
WORKBOOK_FILE = SOURCE_PACK_DIR / "ParcelPilot_Assessment_Data.xlsx"
ACTIONS_LOG_FILE = DATA_DIR / "actions_log.jsonl"

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
# claude-opus-5 by default (highest-quality reasoning over conflicting policy
# sources); override via CLAUDE_MODEL env var (e.g. claude-sonnet-5) for
# cheaper/faster runs during development.
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5")

# Tier1 (simple, read-only queries) always runs on Gemini Flash-Lite.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")

# Tier2 provider is configurable: "claude" (needs ANTHROPIC_API_KEY with an
# active balance), "gemini", or "groq" (default -- Groq's free tier has much
# higher per-minute rate limits than Gemini's, which matters since one tier2
# turn can be several sequential tool calls). See agent.py::run_agent.
TIER2_PROVIDER = os.environ.get("TIER2_PROVIDER", "groq")
GEMINI_API_KEY_TIER2 = os.environ.get("GEMINI_API_KEY_TIER2", "") or GEMINI_API_KEY
GEMINI_TIER2_MODEL = os.environ.get("GEMINI_TIER2_MODEL", "gemini-3.5-flash")

GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")

IST = ZoneInfo("Asia/Kolkata")

# Populated at startup from the workbook README sheet (ingestion/structured.py).
# Kept as a mutable holder so every module that imports `config` sees the same value.
class _Snapshot:
    now: "object" = None  # set to a timezone-aware datetime at startup


SNAPSHOT = _Snapshot()

MAX_TOOL_LOOP_ITERATIONS = 8
