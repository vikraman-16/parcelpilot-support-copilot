"""Parses the PDFs at runtime and tags each chunk with an authority tier.

  1 = contract      signed per-account agreement
  2 = current_policy current support policy / SOP
  3 = product_doc    current product/operations documentation
  4 = deprecated     superseded, never current guidance

(ranking mirrors what 01_Support_Policy_v3 section 1 and 03_Cancellation_SOP
section 3 actually say about precedence)

Tier comes from the filename convention the pack already uses ("Agreement",
"DEPRECATED", "Product_Operations"), not a hardcoded per-file lookup, and
status/effective-date get parsed out of each doc's own header. Swap in edited
or extra documents in the same shape and this should still classify them
right.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from pypdf import PdfReader

from .. import config

TIER_CONTRACT = "contract"
TIER_CURRENT_POLICY = "current_policy"
TIER_PRODUCT_DOC = "product_doc"
TIER_DEPRECATED = "deprecated"

TIER_RANK = {
    TIER_CONTRACT: 1,
    TIER_CURRENT_POLICY: 2,
    TIER_PRODUCT_DOC: 3,
    TIER_DEPRECATED: 4,
}

# Header fields (Status:, Effective:, Account:, ...) are extracted from the
# reflowed text (see _reflow), so each pattern must stop itself at the next
# label or numbered section -- there's no newline left to stop it for us.
_LABEL_ALT = r"(?:Status|Effective|Supersedes|Superseded by|Updated|Account|Customer|Term|Plan)"
_FIELD_STOP = rf"(?=\s+{_LABEL_ALT}:|\s+[0-9]{{1,2}}\.\s+[A-Z]|$)"
_STATUS_RE = re.compile(rf"Status:\s*(.+?){_FIELD_STOP}")
_EFFECTIVE_RE = re.compile(rf"Effective:\s*(.+?){_FIELD_STOP}")
_ACCOUNT_RE = re.compile(r"Account:\s*(ACCT-\d+)")


@dataclass
class Chunk:
    chunk_id: str
    source_file: str
    title: str
    section: str
    text: str
    tier: str
    status: str
    effective: Optional[str]
    account_id: Optional[str] = None
    doc_title: str = ""


def _extract_text(pdf_path: Path) -> str:
    reader = PdfReader(str(pdf_path))
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(pages)


def _reflow(text: str) -> str:
    """pypdf spits these particular PDFs out as roughly one word per line --
    something about how they encode text runs. Any line-based heading
    detector chokes on that, so just collapse everything to single spaces
    and let the regexes below work on normal-looking prose instead."""
    return re.sub(r"\s+", " ", text).strip()


def _classify_tier(filename: str, parsed_status: Optional[str]) -> str:
    lower = filename.lower()
    if "agreement" in lower:
        return TIER_CONTRACT
    if "deprecated" in lower or (parsed_status and "deprecated" in parsed_status.lower()):
        return TIER_DEPRECATED
    if "product_operations" in lower or "known_issues" in lower:
        return TIER_PRODUCT_DOC
    return TIER_CURRENT_POLICY


# Finds where a numbered section starts ("1. Scope and source precedence").
# Just the split point, not the heading text -- after reflowing there's no
# clean edge between a short heading and the sentence that follows it.
_SECTION_BOUNDARY_RE = re.compile(r"(?<![0-9.])[0-9]{1,2}\.\s+(?=[A-Z])")


def _split_sections(reflowed_text: str) -> list[str]:
    """Cut at numbered headings. No headings found? These are one-pagers,
    so falling back to the whole doc as a single chunk is fine."""
    starts = [m.start() for m in _SECTION_BOUNDARY_RE.finditer(reflowed_text)]
    if not starts:
        return [reflowed_text]
    bounds = starts + [len(reflowed_text)]
    return [reflowed_text[bounds[i]:bounds[i + 1]].strip() for i in range(len(starts))]


def _preview_title(section_text: str, max_len: int = 60) -> str:
    """Short, honest label for a section chunk: the start of its own text,
    not a guessed clean heading (see _split_sections docstring)."""
    if len(section_text) <= max_len:
        return section_text
    truncated = section_text[:max_len].rsplit(" ", 1)[0]
    return truncated + "..."


def load_documents(source_dir: Optional[Path] = None) -> list[Chunk]:
    source_dir = source_dir or config.SOURCE_PACK_DIR
    chunks: list[Chunk] = []
    for pdf_path in sorted(source_dir.glob("*.pdf")):
        raw_text = _extract_text(pdf_path)
        reflowed = _reflow(raw_text)

        status_match = _STATUS_RE.search(reflowed)
        status = status_match.group(1).strip() if status_match else "UNKNOWN"
        effective_match = _EFFECTIVE_RE.search(reflowed)
        effective = effective_match.group(1).strip() if effective_match else None
        account_match = _ACCOUNT_RE.search(reflowed)
        account_id = account_match.group(1) if account_match else None
        tier = _classify_tier(pdf_path.name, status)

        doc_title_line = reflowed[:60].rsplit(" ", 1)[0] if len(reflowed) > 60 else reflowed

        for idx, body in enumerate(_split_sections(reflowed)):
            if not body:
                continue
            chunks.append(
                Chunk(
                    chunk_id=f"{pdf_path.stem}::{idx}",
                    source_file=pdf_path.name,
                    title=_preview_title(body),
                    section=_preview_title(body),
                    text=body,
                    tier=tier,
                    status=status,
                    effective=effective,
                    account_id=account_id,
                    doc_title=doc_title_line,
                )
            )
    return chunks
