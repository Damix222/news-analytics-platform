from datetime import datetime
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.contracts import CompanyProfile, FinancialLink, GraphNode, GraphResponse, NewsItem, ProductFlags


def test_decimal_precision_nulls_and_direction(contract_json):
    company = CompanyProfile.model_validate(contract_json("company-full"))
    assert company.revenue_amount == Decimal("123456789012345678901234567890.123456789")
    assert company.model_dump(mode="json")["revenue_amount"] == "123456789012345678901234567890.123456789"
    assert company.company_id == "U_DEMO_001"
    assert company.okved_code == "01.11"
    assert company.is_large_business is None  # DTO never infers units/thresholds.
    partial = CompanyProfile.model_validate(contract_json("company-partial"))
    assert partial.revenue_amount is None
    assert set(partial.product_flags.model_dump().values()) == {None}
    link = FinancialLink.model_validate(contract_json("financial-link"))
    graph = GraphResponse.model_validate(contract_json("graph-response"))
    assert link.payer_id == graph.edges[0].source_node_id
    assert link.beneficiary_id == graph.edges[0].target_node_id
    assert graph.edges[0].model_dump(mode="json")["pay_amount"] == "999999999999999999999999999999.00000001"
    assert graph.nodes[1].profile_available is False


@pytest.mark.parametrize("value", [1.5, 1, True, "NaN", "Infinity", "1e20", "", Decimal("NaN"), Decimal("Infinity")])
def test_money_rejects_lossy_or_non_decimal_input(contract_json, value):
    data = contract_json("company-full")
    data["revenue_amount"] = value
    with pytest.raises(ValidationError):
        CompanyProfile.model_validate(data)


def test_decimal_object_is_supported_without_context_rounding(contract_json):
    data = contract_json("financial-link")
    data["pay_amount"] = Decimal("1E+40")
    assert FinancialLink.model_validate(data).model_dump(mode="json")["pay_amount"] == "1" + "0" * 40


@pytest.mark.parametrize("fixture,model,field,value", [
    ("company-full", CompanyProfile, "company_id", 123),
    ("company-full", CompanyProfile, "group_id", 123),
    ("company-full", CompanyProfile, "okved_code", 1.11),
    ("company-full", CompanyProfile, "is_large_business", "false"),
    ("financial-link", FinancialLink, "payer_id", 123),
    ("financial-link", FinancialLink, "pay_count", 1.5),
    ("financial-link", FinancialLink, "pay_count", True),
    ("financial-link", FinancialLink, "record_count", -1),
    ("financial-link", FinancialLink, "source", "llm"),
    ("graph-node-missing-profile", GraphNode, "attention", "safe"),
    ("graph-node-missing-profile", GraphNode, "profile_available", 0),
    ("graph-response", GraphResponse, "scope", "all"),
])
def test_invalid_scalar_types_and_enums(contract_json, fixture, model, field, value):
    data = contract_json(fixture)
    data[field] = value
    with pytest.raises(ValidationError):
        model.model_validate(data)


def test_product_keys_are_exact(contract_json):
    data = contract_json("product-flags")
    data["credit"] = None
    with pytest.raises(ValidationError):
        ProductFlags.model_validate(data)
    del data["credit"]
    del data["loa"]
    with pytest.raises(ValidationError):
        ProductFlags.model_validate(data)


@pytest.mark.parametrize("value", ["2026-10-20T12:00:00", "2026-10-20", "1792490400", 1792490400, datetime(2026, 10, 20, 12)])
def test_news_requires_timezone(contract_json, value):
    for field in ("published_at", "fetched_at"):
        data = contract_json("news")
        data[field] = value
        with pytest.raises(ValidationError):
            NewsItem.model_validate(data)


def test_nullable_is_required_and_not_defaulted(contract_json):
    data = contract_json("news-undated")
    assert NewsItem.model_validate(data).published_at is None
    del data["fetched_at"]
    with pytest.raises(ValidationError):
        NewsItem.model_validate(data)
    data = contract_json("company-partial")
    del data["revenue_amount"]
    with pytest.raises(ValidationError):
        CompanyProfile.model_validate(data)
