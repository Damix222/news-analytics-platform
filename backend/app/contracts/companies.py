from pydantic import StrictBool

from app.contracts.common import Money, Page, PageQuery, PublicDTO


class ProductFlags(PublicDTO):
    rko: StrictBool | None
    gar: StrictBool | None
    loa: StrictBool | None
    lea: StrictBool | None
    dep: StrictBool | None
    zpp: StrictBool | None
    factoring: StrictBool | None


class DataQuality(PublicDTO):
    profile_complete: StrictBool
    warnings: list[str]


class CompanyProfile(PublicDTO):
    company_id: str
    display_name: str
    group_id: str | None
    client_type: str | None
    okved_code: str | None
    okved_name: str | None
    revenue_amount: Money | None
    is_large_business: StrictBool | None
    city: str | None
    region: str | None
    employee_fns_band: str | None
    employee_spark_band: str | None
    product_flags: ProductFlags
    fts_flag: StrictBool | None
    fts_country_name: str | None
    data_quality: DataQuality


CompanyPage = Page[CompanyProfile]


class CompaniesQuery(PageQuery):
    large_only: bool = True
