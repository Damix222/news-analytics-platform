"""Public access interface for companies and subsequent backend modules."""

from app.modules.access.service import ActorResolver, require_company_access

__all__ = ["ActorResolver", "require_company_access"]
