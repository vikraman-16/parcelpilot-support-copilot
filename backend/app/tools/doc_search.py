"""Document-search tool wrapper around retrieval.DocumentIndex."""
from __future__ import annotations

from ..retrieval import DocumentIndex


def search_policies_and_contracts(index: DocumentIndex, *, query: str, account_id: str | None = None, top_k: int = 5) -> dict:
    hits = index.search(query, account_id=account_id, top_k=top_k)
    return {
        "results": [
            {
                "source_file": h.chunk.source_file,
                "section": h.chunk.section or h.chunk.doc_title,
                "authority_tier": h.chunk.tier,
                "status": h.chunk.status,
                "effective": h.chunk.effective,
                "account_id": h.chunk.account_id,
                "text": h.chunk.text,
                "relevance_score": round(h.score, 2),
            }
            for h in hits
        ],
        "guidance": (
            "authority_tier precedence is contract > current_policy > product_doc > "
            "deprecated. Never base a current answer on a 'deprecated' result -- if one "
            "is the only relevant hit, say the current source doesn't cover this rather "
            "than using it."
        ),
    }
