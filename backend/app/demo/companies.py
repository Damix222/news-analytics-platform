"""Artificial profiles: portfolio IDs and attributes are fictional."""

from app.contracts import CompanyProfile


class SyntheticCompanyRepository:
    def __init__(self):
        self._profiles = {}
        for company_id, industry, code, loa, lea, gar in (
            ("U_10101", "Розничная торговля", "47.91", False, False, True),
            ("U_20202", "Транспорт и логистика", "50.20", True, False, False),
            ("U_30303", "Строительство", "41.20", None, True, False),
        ):
            self._profiles[company_id] = CompanyProfile(
                company_id=company_id,
                display_name=f"Синтетическая компания {company_id} · {industry}",
                group_id=None, client_type=None, okved_code=code,
                okved_name=f"Синтетический профиль · {industry}",
                revenue_amount=None, is_large_business=True, city=None, region=None,
                employee_fns_band=None, employee_spark_band=None,
                product_flags=dict(rko=None, gar=gar, loa=loa, lea=lea,
                                   dep=None, zpp=None, factoring=None),
                fts_flag=None, fts_country_name=None,
                data_quality=dict(profile_complete=False, warnings=[
                    "Все сведения синтетические; это не профиль реальной компании.",
                    "is_large_business=true — синтетический тестовый флаг, "
                    "не подтверждение группового критерия крупного бизнеса.",
                ]),
            )

    def get_by_ids(self, company_ids: tuple[str, ...]) -> list[CompanyProfile]:
        return [self._profiles[key].model_copy(deep=True)
                for key in dict.fromkeys(company_ids) if key in self._profiles]
