from typing import Annotated, Literal

from pydantic import Field, StrictBool

from app.contracts.common import Money, NonNegativeInt, PublicDTO, Scope

Attention = Literal["not_assessed", "flagged", "no_signal", "insufficient_data"]


class FinancialLink(PublicDTO):
    edge_id: str
    payer_id: str
    beneficiary_id: str
    pay_amount: Money
    pay_count: NonNegativeInt
    record_count: NonNegativeInt
    source: Literal["payments_csv"]


class GraphNode(PublicDTO):
    node_id: str
    company_id: str
    display_name: str
    profile_available: StrictBool
    group_id: str | None
    attention: Attention
    reason_refs: list[str]


class GraphEdge(PublicDTO):
    edge_id: str
    source_node_id: str
    target_node_id: str
    pay_amount: Money
    pay_count: NonNegativeInt
    record_count: NonNegativeInt
    is_intra_group: StrictBool | None
    source: Literal["payments_csv"]
    reason_refs: list[str]


class GraphResponse(PublicDTO):
    center_company_id: str
    scope: Scope
    group_id: str | None
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    returned_edges: NonNegativeInt
    has_more: StrictBool
    analysis_id: str | None


class GraphQuery(PublicDTO):
    scope: Scope = "company"
    limit: Annotated[int, Field(ge=1, le=100)] = 10
    analysis_id: str | None = None
