"""Explicit demo selection, never a bank authentication provider."""

from app.contracts import ActorContext
from app.modules.errors import CompanyAccessDenied

_DEMO_COMPANY_IDS = ("U_10101", "U_20202", "U_30303")


class ActorResolver:
    def __init__(self, *, demo_mode: bool):
        self.demo_mode = demo_mode

    def resolve(self, actor_id: str | None) -> ActorContext | None:
        if not self.demo_mode:
            return None
        # Return a new context: consumers cannot mutate the predefined profiles.
        if actor_id == "demo_ceo":
            role = "ceo"
        elif actor_id == "demo_cfo":
            role = "cfo"
        else:
            return None
        return ActorContext(
            actor_id=actor_id, role=role,
            allowed_company_ids=list(_DEMO_COMPANY_IDS), demo=True,
        )


def require_company_access(actor: ActorContext, company_id: str) -> None:
    """Call before reading a profile, graph, news or analysis for a company."""
    if company_id not in actor.allowed_company_ids:
        raise CompanyAccessDenied
