"""Network-free adapter of the existing deterministic builder."""

from app.contracts import BusinessInsight, CompanyProfile, NewsItem
from app.modules.ai import builder
from app.modules.ai.inputs import CompanyFact, InsightRequest, NewsInput
from app.modules.analyses.processor import AnalysisExecutionContext


def company_facts(company: CompanyProfile) -> tuple[CompanyFact, ...]:
    """Only physical fields whose mapping is already confirmed by the catalog contract."""
    fields = [
        ("MAINOKVED_CODE", "Код ОКВЭД", company.okved_code),
        ("MAINOKVED_NAME", "Название ОКВЭД", company.okved_name),
        ("CL_PRODUCT_LOA_MARK", "Признак кредитного продукта (не сумма долга)", company.product_flags.loa),
        ("CL_PRODUCT_LEA_MARK", "Признак лизингового продукта", company.product_flags.lea),
        ("CL_PRODUCT_GAR_MARK", "Признак гарантийного продукта", company.product_flags.gar),
        ("CL_PRODUCT_RKO_MARK", "Признак расчётно-кассового обслуживания", company.product_flags.rko),
        ("CL_PRODUCT_DEP_MARK", "Признак депозитного продукта", company.product_flags.dep),
        ("CL_PRODUCT_ZPP_MARK", "Признак зарплатного проекта", company.product_flags.zpp),
        ("FACTORING_MARK", "Признак факторингового продукта", company.product_flags.factoring),
        ("CL_TYPE", "Тип клиента", company.client_type),
        ("FTS_FLAG", "Наличие записи в базе ФТС (не доказывает импорт или экспорт)",
         company.fts_flag),
        ("FTS_COUNTRY_NAME", "Страна в записи ФТС (не доказывает направление торговли)",
         company.fts_country_name),
    ]
    return tuple(CompanyFact(field, label, ("1" if value else "0") if isinstance(value, bool)
                             else str(value))
                 for field, label, value in fields if value is not None and str(value).strip())


def make_request(analysis_id: str, role: str, company: CompanyProfile,
                 news: NewsItem) -> InsightRequest:
    return InsightRequest(
        analysis_id=analysis_id, company_id=company.company_id, role=role,
        news=NewsInput(**news.model_dump(include={
            "news_id", "title", "body_text", "summary", "source_url", "source_name",
        })), company_facts=company_facts(company), scope="company",
    )


class MockAnalysisProcessor:
    def process(self, context: AnalysisExecutionContext) -> BusinessInsight:
        return builder.build_insight(make_request(
            context.analysis_id, context.role, context.company, context.news,
        ))
