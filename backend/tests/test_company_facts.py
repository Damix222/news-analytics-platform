from datetime import datetime, timezone

from app.demo.companies import SyntheticCompanyRepository
from app.demo.news import demo_news
from app.modules.ai.builder import build_insight
from app.modules.analyses.mock_processor import company_facts, make_request
from app.modules.analyses.service import verify_read_sources


def _profile(**changes):
    base = SyntheticCompanyRepository().get_by_ids(("U_10101",))[0]
    flags = base.product_flags.model_copy(update=changes.pop("flags", {}))
    return base.model_copy(update={"product_flags": flags, **changes})


def test_synthetic_profile_facts_are_unchanged():
    assert [f.csv_field for f in company_facts(_profile())] == [
        "MAINOKVED_CODE", "MAINOKVED_NAME", "CL_PRODUCT_LOA_MARK", "CL_PRODUCT_LEA_MARK",
        "CL_PRODUCT_GAR_MARK",
    ]


def test_full_profile_passes_case_fields_without_numbers():
    company = _profile(
        client_type="Действующий клиент", fts_flag=True, fts_country_name="Китай",
        flags=dict(rko=True, dep=False, zpp=True, factoring=False),
    )
    facts = {f.csv_field: f.value for f in company_facts(company)}
    assert facts["CL_TYPE"] == "Действующий клиент"
    assert facts["FTS_FLAG"] == "1" and facts["FTS_COUNTRY_NAME"] == "Китай"
    assert facts["CL_PRODUCT_RKO_MARK"] == "1" and facts["CL_PRODUCT_DEP_MARK"] == "0"
    assert facts["CL_PRODUCT_ZPP_MARK"] == "1" and facts["FACTORING_MARK"] == "0"
    labels = {f.csv_field: f.label for f in company_facts(company)}
    # A customs record alone does not prove foreign trade; the label says so to the model.
    assert "не доказывает импорт или экспорт" in labels["FTS_FLAG"]
    assert "не доказывает направление торговли" in labels["FTS_COUNTRY_NAME"]
    # Revenue and headcount stay out to avoid prompting unfounded quantitative estimates.
    assert not {"REVENUE_COMPANY", "AMOUNT_WORKERS_FNS_GRADATION",
                "AMOUNT_WORKERS_SPARK_GRADATION"} & facts.keys()


def test_new_facts_survive_source_verification():
    company = _profile(client_type="Действующий клиент", fts_flag=False,
                       flags=dict(rko=True, zpp=False))
    news = demo_news(datetime(2026, 10, 25, tzinfo=timezone.utc))[0]
    request = make_request("a1", "ceo", company, news)
    insight = build_insight(request)
    refs = {r for c in insight.claims for r in c.source_refs}
    assert "company:U_10101:CL_TYPE" in refs and "company:U_10101:CL_PRODUCT_RKO_MARK" in refs
    verify_read_sources(insight, request)
