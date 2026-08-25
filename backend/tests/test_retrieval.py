import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from app.ingestion.docs import TIER_CONTRACT, TIER_CURRENT_POLICY, TIER_DEPRECATED, load_documents
from app.retrieval import DocumentIndex


@pytest.fixture(scope="module")
def index():
    return DocumentIndex(load_documents())


def test_all_six_documents_ingested(index):
    sources = {c.source_file for c in index.chunks}
    assert len(sources) == 6


def test_current_policy_outranks_deprecated_for_same_query(index):
    hits = index.search("P1 first response target Enterprise", top_k=10)
    tiers_in_order = [h.chunk.tier for h in hits]
    current_rank = next((i for i, t in enumerate(tiers_in_order) if t == TIER_CURRENT_POLICY), None)
    deprecated_rank = next((i for i, t in enumerate(tiers_in_order) if t == TIER_DEPRECATED), None)
    assert current_rank is not None
    if deprecated_rank is not None:
        assert current_rank < deprecated_rank


def test_account_boost_prioritises_that_customers_contract(index):
    hits = index.search("cancellation fee", account_id="ACCT-001", top_k=3)
    assert hits[0].chunk.tier == TIER_CONTRACT
    assert hits[0].chunk.account_id == "ACCT-001"


def test_other_customers_contract_is_suppressed(index):
    hits = index.search("cancellation fee", account_id="ACCT-001", top_k=10)
    top_contract_hits = [h for h in hits[:3] if h.chunk.tier == TIER_CONTRACT]
    assert all(h.chunk.account_id == "ACCT-001" for h in top_contract_hits)


def test_deprecated_doc_still_retrievable_if_explicitly_asked(index):
    hits = index.search("Support Policy v2 deprecated", top_k=10)
    assert any(h.chunk.tier == TIER_DEPRECATED for h in hits)
