"""Central configuration: paths, snapshot time, model settings.

The dataset snapshot time is read from the workbook's README sheet at load time
(see ingestion/structured.py) and cached here so every tool/calculation uses the
same "now" instead of the real wall clock, per the assessment's instruction to
treat the snapshot time as the reference time for all time-based questions.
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

# Tier-1 (simple, read-only queries) routes to Gemini Flash-Lite instead of
# Claude -- see routing.py for the classifier and agent.py for the two loops.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash-lite")

IST = ZoneInfo("Asia/Kolkata")

# Populated at startup from the workbook README sheet (ingestion/structured.py).
# Kept as a mutable holder so every module that imports `config` sees the same value.
class _Snapshot:
    now: "object" = None  # set to a timezone-aware datetime at startup


SNAPSHOT = _Snapshot()

MAX_TOOL_LOOP_ITERATIONS = 8
