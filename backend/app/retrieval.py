"""BM25 search over the chunked docs, plus a scoring bonus/penalty by
authority tier: contract beats current policy beats product docs, and a
deprecated doc gets buried (not deleted -- someone can still ask about old
policy and get it back).

Went with BM25 over embeddings mostly because six documents doesn't need
anything fancier, and I'd rather have ranking behaviour I can pin down in a
test than debug a vector store for a corpus this small. Trade-off note is in
ARCHITECTURE.md if the reasoning matters more than the conclusion.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from rank_bm25 import BM25Okapi

from .ingestion.docs import Chunk, TIER_CONTRACT, TIER_CURRENT_POLICY, TIER_PRODUCT_DOC, TIER_DEPRECATED

_TIER_BONUS = {
    TIER_CONTRACT: 3.0,
    TIER_CURRENT_POLICY: 1.0,
    TIER_PRODUCT_DOC: 0.5,
    TIER_DEPRECATED: -5.0,
}
_ACCOUNT_MATCH_BONUS = 2.0

_TOKEN_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


@dataclass
class SearchHit:
    chunk: Chunk
    score: float


class DocumentIndex:
    def __init__(self, chunks: list[Chunk]):
        self.chunks = chunks
        self._corpus_tokens = [_tokenize(f"{c.title} {c.text}") for c in chunks]
        self._bm25 = BM25Okapi(self._corpus_tokens) if chunks else None

    def search(
        self,
        query: str,
        account_id: Optional[str] = None,
        top_k: int = 5,
    ) -> list[SearchHit]:
        if not self._bm25:
            return []
        query_tokens = _tokenize(query)
        raw_scores = self._bm25.get_scores(query_tokens)

        hits: list[SearchHit] = []
        for chunk, raw_score in zip(self.chunks, raw_scores):
            score = float(raw_score) + _TIER_BONUS.get(chunk.tier, 0.0)
            if account_id and chunk.account_id == account_id:
                score += _ACCOUNT_MATCH_BONUS
            if account_id and chunk.tier == TIER_CONTRACT and chunk.account_id and chunk.account_id != account_id:
                # A different customer's contract is essentially never relevant.
                score -= 10.0
            hits.append(SearchHit(chunk=chunk, score=score))

        hits.sort(key=lambda h: h.score, reverse=True)
        return hits[:top_k]
