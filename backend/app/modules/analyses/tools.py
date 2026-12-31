"""Company-bound live tools; only backend-owned sources cross this boundary."""
from typing import Protocol

from app.contracts import ActorContext, BankEvidence, BusinessInsight, GraphQuery
from app.contracts.graph import FinancialLink
from app.modules.access import require_company_access
from app.modules.ai.builder import build_insight
from app.modules.ai.inputs import InsightRequest
from app.modules.ai.orchestrator import MAX_GRAPH_LINKS, bind_context_sources
from app.modules.graph.service import GraphService


class SourceUnavailable(Exception):
    """A configured source cannot be read or independently verified."""


class BankSource(Protocol):
    def search_bank_analytics(self, query: str) -> list[dict]: ...
    def check_evidence(self, evidence_id: str) -> dict | None: ...


class LiveAnalysisTools:
    def __init__(self, actor: ActorContext, company_id: str,
                 graph: GraphService | None = None, bank: BankSource | None = None):
        self._actor = actor.model_copy(deep=True)
        self._company_id, self._graph, self._bank = company_id, graph, bank
        self._graph_seen: list[dict] = []
        self._bank_seen: dict[str, dict] = {}

    def get_graph_links(self, company_id: str) -> list[dict]:
        require_company_access(self._actor, company_id)
        if company_id != self._company_id or self._graph is None:
            raise SourceUnavailable
        result = self._graph.get(self._actor, company_id, GraphQuery(limit=MAX_GRAPH_LINKS))
        links = [FinancialLink(
            edge_id=e.edge_id, payer_id=e.source_node_id, beneficiary_id=e.target_node_id,
            pay_amount=e.pay_amount, pay_count=e.pay_count, record_count=e.record_count,
            source=e.source,
        ).model_dump(mode="json") for e in result.edges]
        self._graph_seen = links
        return links

    def search_bank_analytics(self, query: str) -> list[dict]:
        require_company_access(self._actor, self._company_id)
        if self._bank is None:
            raise SourceUnavailable
        return self._bank.search_bank_analytics(query)

    def check_evidence(self, evidence_id: str) -> dict | None:
        require_company_access(self._actor, self._company_id)
        if self._bank is None:
            raise SourceUnavailable
        raw = self._bank.check_evidence(evidence_id)
        if raw is None:
            return None
        evidence = BankEvidence.model_validate(raw)
        if evidence.evidence_id != evidence_id or not evidence.text.strip():
            raise SourceUnavailable
        payload = evidence.model_dump(mode="json")
        self._bank_seen[evidence_id] = payload
        return payload

    def verified_sources(self) -> tuple[list[dict], list[dict]]:
        # Use only the exact source snapshots consumed by this execution.
        # New records or approvals appearing during generation are not promoted.
        banks = []
        for key, previous in list(self._bank_seen.items()):
            if previous["review_status"] != "reviewed":
                continue
            current = self.check_evidence(key)
            if current != previous:
                raise SourceUnavailable
            banks.append(current)
        previous_links = self._graph_seen[:]
        if previous_links and self.get_graph_links(self._company_id) != previous_links:
            raise SourceUnavailable
        links = []
        for raw in previous_links:
            row = FinancialLink.model_validate(raw)
            if row.payer_id == self._company_id and row.beneficiary_id != self._company_id:
                other = row.beneficiary_id
            elif row.beneficiary_id == self._company_id and row.payer_id != self._company_id:
                other = row.payer_id
            else:
                raise SourceUnavailable
            links.append({"edge_id": row.edge_id, "counterparty_id": other})
        return banks, links


def verify_live_sources(result: BusinessInsight, request: InsightRequest,
                        sources: LiveAnalysisTools) -> BusinessInsight:
    banks, links = sources.verified_sources()
    expected = build_insight(request, bank_evidence=banks, graph_links=links, structured=True)
    bind_context_sources(expected)
    facts = {c.claim_id: c for c in expected.claims if c.kind != "ai_hypothesis"}
    actual = {c.claim_id: c for c in result.claims if c.kind != "ai_hypothesis"}
    if actual != facts or result.bank_position != expected.bank_position:
        raise SourceUnavailable
    if result.graph_highlights != expected.graph_highlights:
        raise SourceUnavailable
    expected_hypotheses = {c.claim_id: c for c in expected.claims if c.kind == "ai_hypothesis"}
    actual_hypotheses = {c.claim_id: c for c in result.claims if c.kind == "ai_hypothesis"}
    if actual_hypotheses.keys() != expected_hypotheses.keys():
        raise SourceUnavailable
    for key, claim in actual_hypotheses.items():
        if claim.source_refs != expected_hypotheses[key].source_refs:
            raise SourceUnavailable
        if not claim.text.strip() or any(char.isdigit() for char in claim.text):
            raise SourceUnavailable
    live_items = [result.event_summary, result.why_relevant, *result.risks,
                  *result.opportunities, *result.possible_actions]
    expected_items = [expected.event_summary, expected.why_relevant, *expected.risks,
                      *expected.opportunities, *expected.possible_actions]
    metadata = lambda item: (item.item_id, item.claim_ids, item.source_refs, item.epistemic_status)
    if [metadata(i) for i in live_items] != [metadata(i) for i in expected_items]:
        raise SourceUnavailable
    if result.event_summary != expected.event_summary:
        raise SourceUnavailable
    # Every generated item shows exactly the text of its own hypothesis claim:
    # the explanation, the risk, the opportunity and the role's check.
    for item in [result.why_relevant, *result.risks, *result.opportunities,
                 *result.possible_actions]:
        if not any(c.text == item.text and c.claim_id in item.claim_ids for c in actual_hypotheses.values()):
            raise SourceUnavailable
    return result
