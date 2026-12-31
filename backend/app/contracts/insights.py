"""Local provenance invariants; source resolution belongs to completion services."""

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from app.contracts.common import LLMMode, PublicDTO, Role, Scope, Timestamp, unique


SourceRef = Annotated[
    str, Field(pattern=r"^(?:(?:news|payment|bank):[^:\s]+|company:[^:\s]+:[^:\s]+)$")
]
SourceRefs = Annotated[list[SourceRef], Field(min_length=1)]
ClaimIDs = Annotated[list[str], Field(min_length=1)]


class Claim(PublicDTO):
    claim_id: str
    kind: Literal["news_fact", "company_fact", "payment_fact", "bank_analysis", "ai_hypothesis"]
    text: str
    source_refs: SourceRefs
    uncertainty: str | None

    @model_validator(mode="after")
    def check_sources(self):
        unique(self.source_refs, "claim sources")
        prefix = {
            "news_fact": "news:", "company_fact": "company:",
            "payment_fact": "payment:", "bank_analysis": "bank:",
        }.get(self.kind)
        if prefix and not any(ref.startswith(prefix) for ref in self.source_refs):
            raise ValueError("Claim kind requires a matching source reference")
        return self


class EvidenceLinkedItem(PublicDTO):
    item_id: str
    text: str
    claim_ids: ClaimIDs
    source_refs: SourceRefs
    epistemic_status: Literal["supported", "hypothesis"]

    @field_validator("claim_ids", "source_refs")
    @classmethod
    def no_duplicates(cls, value: list[str]) -> list[str]:
        return unique(value, "item references")


class BankPosition(PublicDTO):
    status: Literal["supported", "not_found"]
    summary: str | None
    claim_ids: list[str]
    evidence_ids: list[str]

    @model_validator(mode="after")
    def check_state(self):
        unique(self.claim_ids, "bank claims")
        unique(self.evidence_ids, "bank evidence")
        if self.status == "not_found":
            if self.summary is not None or self.claim_ids or self.evidence_ids:
                raise ValueError("not_found requires null summary and empty references")
        elif not self.summary or not self.summary.strip() or not self.claim_ids or not self.evidence_ids:
            raise ValueError("supported requires summary, claims and evidence")
        return self


class GraphHighlight(PublicDTO):
    node_id: str
    attention: Literal["flagged", "no_signal", "insufficient_data"]
    explanation: EvidenceLinkedItem


class BusinessInsight(PublicDTO):
    analysis_id: str
    company_id: str
    scope: Scope
    role: Role
    news_id: str
    event_summary: EvidenceLinkedItem
    why_relevant: EvidenceLinkedItem
    risks: list[EvidenceLinkedItem]
    opportunities: list[EvidenceLinkedItem]
    possible_actions: list[EvidenceLinkedItem]
    claims: list[Claim]
    bank_position: BankPosition
    limitations: list[str]
    graph_highlights: list[GraphHighlight]
    generated_at: Timestamp
    llm_mode: LLMMode

    @model_validator(mode="after")
    def check_provenance(self):
        unique([claim.claim_id for claim in self.claims], "claim IDs")
        by_id = {claim.claim_id: claim for claim in self.claims}

        def resolve(ids: list[str]) -> list[Claim]:
            if any(claim_id not in by_id for claim_id in ids):
                raise ValueError("Unknown claim ID")
            return [by_id[claim_id] for claim_id in ids]

        items = [
            self.event_summary, self.why_relevant, *self.risks,
            *self.opportunities, *self.possible_actions,
            *(highlight.explanation for highlight in self.graph_highlights),
        ]
        for item in items:
            claims = resolve(item.claim_ids)
            expected = sorted({ref for claim in claims for ref in claim.source_refs})
            if item.source_refs != expected:
                raise ValueError("Item sources must equal the sorted union of its claim sources")
            if any(claim.kind == "ai_hypothesis" for claim in claims) and item.epistemic_status != "hypothesis":
                raise ValueError("An AI hypothesis cannot be marked supported")

        if self.bank_position.status == "supported":
            bank_claims = resolve(self.bank_position.claim_ids)
            if any(claim.kind != "bank_analysis" for claim in bank_claims):
                raise ValueError("Bank position must use bank_analysis claims")
            expected_ids = {
                ref.removeprefix("bank:") for claim in bank_claims
                for ref in claim.source_refs if ref.startswith("bank:")
            }
            if set(self.bank_position.evidence_ids) != expected_ids:
                raise ValueError("Bank evidence IDs must match bank references exactly")
        # No repository or BankEvidence is present here: reviewed/content/date,
        # graph membership and actor permissions MUST still be checked by services.
        return self
