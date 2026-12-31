from pydantic import StrictBool

from app.contracts.common import PublicDTO, Role


class ActorContext(PublicDTO):
    """Server-owned context, never a trusted analysis request body."""

    actor_id: str
    role: Role
    allowed_company_ids: list[str]
    demo: StrictBool
