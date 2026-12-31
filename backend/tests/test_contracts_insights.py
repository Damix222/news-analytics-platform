import pytest
from pydantic import ValidationError

from app.contracts import BankEvidence, BankPosition, BusinessInsight, Claim, EvidenceLinkedItem


@pytest.mark.parametrize("refs", [[], ["unknown:id"], ["news:"], ["company:U_DEMO_001"], ["company:U_DEMO_001:"], ["news:id:extra"], ["bank:bad id"], ["news:news_demo_001", "news:news_demo_001"]])
def test_claim_rejects_bad_or_duplicate_refs(contract_json, refs):
    data = contract_json("claim-demo-news")
    data["source_refs"] = refs
    with pytest.raises(ValidationError):
        Claim.model_validate(data)


@pytest.mark.parametrize("kind", ["news_fact", "company_fact", "payment_fact", "bank_analysis"])
def test_claim_requires_own_source_kind(contract_json, kind):
    data = contract_json("claim-demo-news")
    data["kind"] = kind
    data["source_refs"] = ["payment:edge_demo_001"] if kind != "payment_fact" else ["news:news_demo_001"]
    with pytest.raises(ValidationError):
        Claim.model_validate(data)


def test_cross_references_are_allowed(contract_json):
    data = contract_json("claim-demo-news")
    data["source_refs"] += ["company:U_DEMO_001:CL_PRODUCT_LOA_MARK", "payment:edge_demo_001", "bank:evidence_demo_001"]
    assert len(Claim.model_validate(data).source_refs) == 4


@pytest.mark.parametrize("field,value", [("claim_ids", []), ("source_refs", []), ("claim_ids", ["a", "a"]), ("source_refs", ["news:a", "news:a"])])
def test_item_requires_unique_nonempty_references(contract_json, field, value):
    data = contract_json("evidence-linked-item")
    data[field] = value
    with pytest.raises(ValidationError):
        EvidenceLinkedItem.model_validate(data)


@pytest.mark.parametrize("mutation", [
    "unknown_claim", "duplicate_claim", "extra_ref", "missing_ref", "wrong_order",
    "hypothesis_supported", "highlight_unknown", "highlight_extra", "highlight_supported",
    "bank_wrong_refs", "bank_wrong_kind", "bank_unknown_claim", "old_bank_field",
    "generated_naive", "invalid_llm_mode",
])
def test_insight_rejects_broken_provenance(contract_json, mutation):
    data = contract_json("business-insight-bank-structural")
    if mutation == "unknown_claim":
        data["event_summary"]["claim_ids"] = ["missing"]
    elif mutation == "duplicate_claim":
        data["claims"].append(data["claims"][0])
    elif mutation == "extra_ref":
        data["event_summary"]["source_refs"].append("news:extra")
    elif mutation == "missing_ref":
        data["why_relevant"]["source_refs"] = ["news:news_demo_001"]
    elif mutation == "wrong_order":
        data["why_relevant"]["source_refs"].reverse()
    elif mutation == "hypothesis_supported":
        data["why_relevant"]["epistemic_status"] = "supported"
    elif mutation == "highlight_unknown":
        data["graph_highlights"][0]["explanation"]["claim_ids"] = ["missing"]
    elif mutation == "highlight_extra":
        data["graph_highlights"][0]["explanation"]["source_refs"].append("news:extra")
    elif mutation == "highlight_supported":
        data["graph_highlights"][0]["explanation"].update(claim_ids=["claim_demo_hypothesis"], source_refs=data["why_relevant"]["source_refs"], epistemic_status="supported")
    elif mutation == "bank_wrong_refs":
        data["bank_position"]["evidence_ids"] = ["different"]
    elif mutation == "bank_wrong_kind":
        data["bank_position"]["claim_ids"] = ["claim_demo_news"]
    elif mutation == "bank_unknown_claim":
        data["bank_position"]["claim_ids"] = ["missing"]
    elif mutation == "old_bank_field":
        data["bank_evidence_ids"] = []
    elif mutation == "generated_naive":
        data["generated_at"] = "2026-10-20T12:00:00"
    elif mutation == "invalid_llm_mode":
        data["llm_mode"] = "automatic"
    with pytest.raises(ValidationError):
        BusinessInsight.model_validate(data)


def test_overlapping_claim_sources_are_unioned_without_mutation(contract_json):
    data = contract_json("business-insight")
    assert len(data["why_relevant"]["claim_ids"]) == 2
    assert data["claims"][1]["source_refs"][0] in data["claims"][2]["source_refs"]
    result = BusinessInsight.model_validate(data)
    assert result.model_dump(mode="json")["why_relevant"] == data["why_relevant"]


@pytest.mark.parametrize("fixture,field,value", [
    ("bank-position-not-found", "summary", "Claimed position"),
    ("bank-position-not-found", "claim_ids", ["claim"]),
    ("bank-position-not-found", "evidence_ids", ["evidence"]),
    ("bank-position-supported-structural", "summary", " "),
    ("bank-position-supported-structural", "claim_ids", []),
    ("bank-position-supported-structural", "evidence_ids", []),
    ("bank-position-supported-structural", "claim_ids", ["a", "a"]),
    ("bank-position-supported-structural", "evidence_ids", ["a", "a"]),
])
def test_bank_position_states(contract_json, fixture, field, value):
    data = contract_json(fixture)
    data[field] = value
    with pytest.raises(ValidationError):
        BankPosition.model_validate(data)


@pytest.mark.parametrize("field,value", [("page_number", 0), ("chunk_index", -1), ("document_date", "2026-10-20T00:00:00Z"), ("document_date", 1792490400), ("review_status", "approved"), ("source_kind", "news")])
def test_bank_evidence_fields(contract_json, field, value):
    data = contract_json("bank-evidence-unreviewed")
    data[field] = value
    with pytest.raises(ValidationError):
        BankEvidence.model_validate(data)


def test_structural_validation_does_not_certify_reviewed_or_source_existence(contract_json):
    # This pair intentionally passes local validation: no repository is available.
    # A future completion service MUST reject unreviewed evidence for bank_analysis.
    evidence = BankEvidence.model_validate(contract_json("bank-evidence-unreviewed"))
    insight = BusinessInsight.model_validate(contract_json("business-insight-bank-structural"))
    assert evidence.review_status == "unreviewed"
    assert evidence.document_date is None
    assert insight.bank_position.evidence_ids == [evidence.evidence_id]
    data = contract_json("business-insight")
    data["graph_highlights"][0]["node_id"] = "not_in_any_graph"
    assert BusinessInsight.model_validate(data).graph_highlights[0].node_id == "not_in_any_graph"
