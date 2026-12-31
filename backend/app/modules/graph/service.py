from app.contracts import ActorContext, GraphEdge, GraphNode, GraphQuery, GraphResponse
from app.modules.access import require_company_access
from app.modules.companies.service import CompanyService
from app.modules.graph.repository import GraphRepository
from app.modules.news.feed import GroupAnalysisNotEnabled


class GraphOverlayNotEnabled(Exception):
    """Reserved analysis overlay cannot be silently ignored."""


class GraphService:
    def __init__(self, companies: CompanyService, repository: GraphRepository):
        self.companies = companies
        self.repository = repository

    def get(self, actor: ActorContext, company_id: str, query: GraphQuery) -> GraphResponse:
        require_company_access(actor, company_id)
        if query.scope != "company":
            raise GroupAnalysisNotEnabled
        center = self.companies.get(actor, company_id)
        if query.analysis_id is not None:
            raise GraphOverlayNotEnabled
        links, has_more = self.repository.get_links(company_id, query.limit)
        ids = {company_id}
        for link in links:
            ids.update((link.payer_id, link.beneficiary_id))
        # Fetch only allowed counterparties, once; excluded/missing profiles are omitted.
        allowed = tuple(sorted((ids - {company_id}) & set(actor.allowed_company_ids)))
        profiles = {profile.company_id: profile for profile in self.companies._profiles(allowed)} if allowed else {}
        profiles[company_id] = center
        nodes = []
        for key in [company_id, *sorted(ids - {company_id})]:
            profile = profiles.get(key)
            nodes.append(GraphNode(
                node_id=key, company_id=key,
                display_name=profile.display_name if profile else f"Контрагент {key}",
                profile_available=profile is not None,
                group_id=profile.group_id if profile else None,
                attention="not_assessed", reason_refs=[],
            ))
        groups = {node.node_id: node.group_id for node in nodes}
        edges = []
        for link in links:
            source_group, target_group = groups[link.payer_id], groups[link.beneficiary_id]
            edges.append(GraphEdge(
                edge_id=link.edge_id, source_node_id=link.payer_id,
                target_node_id=link.beneficiary_id, pay_amount=link.pay_amount,
                pay_count=link.pay_count, record_count=link.record_count,
                is_intra_group=(source_group == target_group)
                if source_group is not None and target_group is not None else None,
                source=link.source, reason_refs=[],
            ))
        return GraphResponse(
            center_company_id=company_id, scope="company", group_id=center.group_id,
            nodes=nodes, edges=edges, returned_edges=len(edges), has_more=has_more,
            analysis_id=None,
        )
