from app.contracts import ActorContext, CompaniesQuery, CompanyPage, CompanyProfile
from app.modules.access import require_company_access
from app.modules.companies.repository import CompanyRepository
from app.modules.errors import CatalogUnavailable, CompanyNotFound


class CompanyService:
    def __init__(self, repository: CompanyRepository):
        self.repository = repository

    def _profiles(self, company_ids: tuple[str, ...]) -> list[CompanyProfile]:
        profiles = list(self.repository.get_by_ids(company_ids))
        ids = [profile.company_id for profile in profiles]
        # Fail closed on an adapter violating its boundary (including duplicates).
        if len(ids) != len(set(ids)) or not set(ids).issubset(company_ids):
            raise CatalogUnavailable
        return profiles

    def list(self, actor: ActorContext, query: CompaniesQuery) -> CompanyPage:
        ids = tuple(sorted(set(actor.allowed_company_ids)))
        profiles = self._profiles(ids)
        if query.large_only:
            profiles = [p for p in profiles if p.is_large_business is True]
        profiles.sort(key=lambda p: p.company_id)
        return CompanyPage(
            items=profiles[query.offset:query.offset + query.limit],
            total=len(profiles), limit=query.limit, offset=query.offset,
        )

    def get(self, actor: ActorContext, company_id: str) -> CompanyProfile:
        require_company_access(actor, company_id)
        profiles = self._profiles((company_id,))
        if not profiles:
            raise CompanyNotFound
        return profiles[0]
