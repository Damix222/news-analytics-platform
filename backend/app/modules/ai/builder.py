"""Deterministic, contract-valid insight construction.

Policy enforced here, in one place:

1. Claims are derived only from data the caller supplied. The only Claim kinds
   emitted are `news_fact`, `company_fact` and `ai_hypothesis`; nothing is
   invented about payments or bank positions.
2. A source reference appears only when the underlying datum really was passed
   in (a `news:` ref requires the news item; a `company:` ref requires a
   matching `CompanyFact`).
3. The social types announced (`event_summary`, `why_relevant`, `risks`,
   `opportunities`, `possible_actions`) are `EvidenceLinkedItem`s whose
   `source_refs` must equal the *sorted union* of their claims' refs — that is
   exactly what the shared contracts validator enforces.
4. Any claim that cannot be anchored to supplied data is refused. When the
   input is too weak, the module raises `InsufficientContext` instead of
   improvising, so the caller can surface "not enough information".

No HTTP, no LLM, no quota: this layer stays network-free and unit-testable
with a mocked/absent key.
"""

from datetime import datetime, timezone
from typing import Sequence

from app.contracts import (
    BankPosition,
    BusinessInsight,
    Claim,
    EvidenceLinkedItem,
    GraphHighlight,
)
from app.modules.ai.errors import EmptyNews, InsufficientContext, InvalidInsightRequest
from app.modules.ai.inputs import CompanyFact, NewsInput, InsightRequest

# Bounds for text copied out of external material.
MAX_BANK_FRAGMENT_CHARS = 400


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _news_ref(news_id: str) -> str:
    return f"news:{news_id}"


def _company_ref(company_id: str, csv_field: str) -> str:
    return f"company:{company_id}:{csv_field}"


def _validate_request(request: InsightRequest) -> None:
    if not request.analysis_id or not request.company_id:
        raise InvalidInsightRequest("analysis_id and company_id are required")
    if request.role not in {"ceo", "cfo"}:
        raise InvalidInsightRequest("role must be 'ceo' or 'cfo'")
    if not request.news.news_id:
        raise InvalidInsightRequest("news_id is required")
    if request.scope != "company":
        raise InvalidInsightRequest("only company scope is supported in P0")


def _build_event_summary(request: InsightRequest) -> tuple[Claim, EvidenceLinkedItem]:
    """Facts that are *directly stated* in the supplied news item."""
    ref = _news_ref(request.news.news_id)
    text = (
        request.news.title.strip()
        or (request.news.summary or "").strip()
        or request.news.body_text.strip()
    )
    if not text:
        raise EmptyNews("Нет ни заголовка, ни описания, ни текста новости")
    claim = Claim(
        claim_id=f"{request.analysis_id}.e",
        kind="news_fact",
        text=f"Новость: {text}",
        source_refs=[ref],
        uncertainty=None,
    )
    item = EvidenceLinkedItem(
        item_id=f"{request.analysis_id}.e",
        text=text,
        claim_ids=[claim.claim_id],
        source_refs=[ref],
        epistemic_status="supported",
    )
    return claim, item


def _build_company_fact_claims(request: InsightRequest) -> list[Claim]:
    """One `company_fact` per actually supplied, non-null attribute."""
    claims = []
    seen: dict[str, str] = {}
    for fact in request.company_facts:
        if fact.value is None or not fact.csv_field:
            continue
        # Identical values may share a claim, but contradictory values cannot
        # be treated as a confirmed fact without an agreed resolution policy.
        if fact.csv_field in seen:
            if seen[fact.csv_field] != fact.value:
                raise InsufficientContext("Противоречивые сведения о компании: анализ невозможен")
            continue
        seen[fact.csv_field] = fact.value
        ref = _company_ref(request.company_id, fact.csv_field)
        claims.append(
            Claim(
                claim_id=f"{request.analysis_id}.c.{fact.csv_field}",
                kind="company_fact",
                text=f"{fact.label}: {fact.value}",
                source_refs=[ref],
                uncertainty=None,
            )
        )
    return claims


def _build_hypothesis(request: InsightRequest, fact_claims: list[Claim]) -> Claim | None:
    """Cautious, role-aware hypothesis anchored only to supplied facts.

    The text never states a specific financial loss: it cannot be computed from
    the input and must not be guessed. Refs are the *grounds* for the
    hypothesis, exactly as the contracts require.
    """
    news_ref = _news_ref(request.news.news_id)
    refs = sorted({news_ref, *(ref for claim in fact_claims for ref in claim.source_refs)})
    described = "; ".join(claim.text for claim in fact_claims)
    if request.role == "cfo":
        text = (
            "Событие из новости может затрагивать финансовые условия компании "
            f"({described}). Точный эффект на финансовый результат по имеющимся данным не рассчитан."
        )
    else:
        text = (
            "Событие из новости может требовать управленческого внимания "
            f"({described}). Проверка масштаба и последствий по имеющимся данным не проводилась."
        )
    return Claim(
        claim_id=f"{request.analysis_id}.h",
        kind="ai_hypothesis",
        text=text,
        source_refs=refs,
        uncertainty="Масштаб и вероятность влияния неизвестны",
    )


def _linked(analysis_id: str, suffix: str, text: str, claims: list[Claim], status: str) -> EvidenceLinkedItem:
    """Build an item whose refs are the sorted union of its claims' refs."""
    refs = sorted({ref for claim in claims for ref in claim.source_refs})
    return EvidenceLinkedItem(
        item_id=f"{analysis_id}.{suffix}",
        text=text,
        claim_ids=[claim.claim_id for claim in claims],
        source_refs=refs,
        epistemic_status=status,
    )


def _build_bank_position(
    bank_claims: list[Claim], bank_evidence: Sequence[dict] | None
) -> BankPosition:
    """Describe bank material as a quoted source, never as a stance on the event.

    `supported` is allowed by the contracts only when every evidence id is
    `reviewed` (checked upstream in the orchestrator and again here). The
    summary always names the document date so a historical paper is not read as
    the bank's current position.
    """
    if not bank_claims:
        return BankPosition(
            status="not_found", summary=None, claim_ids=[], evidence_ids=[]
        )
    evidence_ids = [
        claim.source_refs[0].removeprefix("bank:") for claim in bank_claims
    ]
    dates = sorted(
        {
            str(item.get("document_date"))
            for item in (bank_evidence or ())
            if (item or {}).get("evidence_id") in evidence_ids
            and item.get("document_date")
        }
    )
    date_part = f" (дата документа: {', '.join(dates)})" if dates else ""
    return BankPosition(
        status="supported",
        summary=(
            f"Приведены проверенные фрагменты банковских материалов: "
            f"{len(bank_claims)}{date_part}. Это цитаты документов, а не "
            "подтверждённая позиция банка по данному событию."
        ),
        claim_ids=[claim.claim_id for claim in bank_claims],
        evidence_ids=evidence_ids,
    )


def _build_bank_claims(
    analysis_id: str, bank_evidence: Sequence[dict] | None
) -> list[Claim]:
    """Turn *reviewed* bank fragments into `bank_analysis` claims.

    Only `review_status == "reviewed"` material is used: an unreviewed OCR
    candidate is not a bank statement and must never back a claim. Each claim
    quotes the fragment and names its document/page so the user can verify it.
    """
    claims: list[Claim] = []
    seen: set[str] = set()
    for item in bank_evidence or ():
        if (item or {}).get("review_status") != "reviewed":
            continue
        evidence_id = str(item.get("evidence_id") or "").strip()
        text = " ".join(str(item.get("text") or "").split())
        if not evidence_id or not text or evidence_id in seen:
            continue
        seen.add(evidence_id)
        title = str(item.get("document_title") or "").strip()
        page = item.get("page_number")
        location = ", ".join(
            part for part in (title, f"стр. {page}" if page else "") if part
        )
        claims.append(
            Claim(
                claim_id=f"{analysis_id}.bank.{len(claims) + 1}",
                kind="bank_analysis",
                text=(
                    f"Банковский материал ({location}): "
                    f"{text[:MAX_BANK_FRAGMENT_CHARS]}"
                ),
                source_refs=[f"bank:{evidence_id}"],
                uncertainty=(
                    "Фрагмент относится к указанному документу; применимость его "
                    "вывода именно к этому событию не подтверждена"
                ),
            )
        )
    return claims


def _build_graph_highlights(
    analysis_id: str, graph_links: Sequence[dict] | None
) -> tuple[list[Claim], list[GraphHighlight]]:
    """Map supplied graph edges to `payment_fact` claims and highlights.

    An observed payment/edge proves only that a link exists: it says nothing
    about delivery, volume or the direction of the news impact. Hence the
    attention is `insufficient_data`, never `flagged`.
    """
    claims: list[Claim] = []
    highlights: list[GraphHighlight] = []
    for index, link in enumerate(graph_links or (), start=1):
        edge_id = str((link or {}).get("edge_id") or "").strip()
        node_id = str(
            link.get("counterparty_id") or link.get("node_id") or ""
        ).strip()
        if not edge_id or not node_id:
            continue
        claim = Claim(
            claim_id=f"{analysis_id}.pay.{index}",
            kind="payment_fact",
            text=(
                f"В графе есть наблюдаемая финансовая связь {edge_id} с узлом "
                f"{node_id}; объём и поставка по ней не подтверждены"
            ),
            source_refs=[f"payment:{edge_id}"],
            uncertainty="Наблюдаемый платёж не доказывает поставку или объём",
        )
        claims.append(claim)
        highlights.append(
            GraphHighlight(
                node_id=node_id,
                attention="insufficient_data",
                explanation=EvidenceLinkedItem(
                    item_id=f"{analysis_id}.graph.{index}",
                    text=(
                        "Связь присутствует в финансовом графе, но влияние "
                        "события на неё по имеющимся данным не установлено"
                    ),
                    claim_ids=[claim.claim_id],
                    source_refs=sorted(claim.source_refs),
                    epistemic_status="supported",
                ),
            )
        )
    return claims, highlights


def _limitations(bank_claims: list[Claim], highlights: list[GraphHighlight]) -> list[str]:
    """Explicit, honest boundaries of this particular analysis."""
    items = [
        "LLM не вызывалась (llm_mode=mock): гипотеза собрана детерминированно",
        "Точный финансовый эффект не рассчитан: исходные данные этого не позволяют",
    ]
    if bank_claims:
        items.append(
            "Банковские фрагменты приведены как цитаты документов; позиция банка "
            "именно по этому событию ими не подтверждена"
        )
    else:
        items.append(
            "Подтверждённая позиция банка не найдена: проверенных (reviewed) "
            "банковских фрагментов не передано"
        )
    if highlights:
        items.append(
            "Наличие связи в финансовом графе не подтверждает поставку, объём "
            "или направление влияния события"
        )
    else:
        items.append(
            "Финансовый граф не предоставил связей: влияние на контрагентов не оценено"
        )
    return items


RISK_TEMPLATE = (
    "Возможны изменения в условиях работы компании; конкретный "
    "финансовый ущерб по имеющимся данным не рассчитан."
)
OPPORTUNITY_TEMPLATE = (
    "Возможности для компании по имеющимся данным не выделены."
)
ACTION_TEMPLATE = (
    "Проверить применимость события к собственным условиям и договорам "
    "по доступным внутренним данным."
)
# Live answer parts. Each is its own `ai_hypothesis` claim with the grounds of
# the main hypothesis, so the self-check can judge every part separately.
HYPOTHESIS_PARTS = (("risk", RISK_TEMPLATE), ("opportunity", OPPORTUNITY_TEMPLATE),
                    ("action", ACTION_TEMPLATE))


def hypothesis_part_id(analysis_id: str, part: str) -> str:
    return f"{analysis_id}.h.{part}"


def build_insight(
    request: InsightRequest,
    *,
    bank_evidence: Sequence[dict] | None = None,
    graph_links: Sequence[dict] | None = None,
    structured: bool = False,
) -> BusinessInsight:
    """Return a contract-valid `BusinessInsight` for the supplied inputs.

    Args:
        request: analysis input.
        bank_evidence: verified bank fragments (`BankEvidence`-shaped dicts).
            Only `review_status == "reviewed"` entries are used; anything else
            is ignored, so an unreviewed OCR candidate never becomes a fact.
        graph_links: observed graph edges (`edge_id` plus a counterparty id).
        structured: Live layout. Risk, opportunity and action each get their
            own `ai_hypothesis` claim, filled later by the model's answer; the
            texts here are honest placeholders. Mock keeps the old layout.

    Raises:
        InvalidInsightRequest: structurally unusable input.
        EmptyNews: title, summary and article body are all blank.
        InsufficientContext: company facts are missing or contradictory, so no
            supported company context is available for relevance/risk claims.
    """
    _validate_request(request)
    event_claim, event_item = _build_event_summary(request)
    fact_claims = _build_company_fact_claims(request)

    if not fact_claims:
        # Without confirmed company attributes any "impact" would be invented.
        raise InsufficientContext(
            "Нет подтверждённых сведений о компании, чтобы построить анализ"
        )

    bank_claims = _build_bank_claims(request.analysis_id, bank_evidence)
    bank_position = _build_bank_position(bank_claims, bank_evidence)
    graph_claims, graph_highlights = _build_graph_highlights(
        request.analysis_id, graph_links
    )

    hypothesis = _build_hypothesis(request, fact_claims)
    parts = {
        part: Claim(
            claim_id=hypothesis_part_id(request.analysis_id, part),
            kind="ai_hypothesis",
            text=text,
            source_refs=list(hypothesis.source_refs),
            uncertainty=hypothesis.uncertainty,
        )
        for part, text in HYPOTHESIS_PARTS
    } if structured else {}
    claims = [event_claim, *fact_claims, *bank_claims, *graph_claims, hypothesis,
              *parts.values()]

    why_relevant = _linked(
        request.analysis_id, "why",
        "Событие новости сопоставлено с подтверждёнными признаками компании; "
        "прямое влияние документально не подтверждено.",
        [event_claim, *bank_claims, hypothesis], "hypothesis",
    )
    risks = [
        _linked(
            request.analysis_id, "risk", RISK_TEMPLATE,
            [parts.get("risk", hypothesis)], "hypothesis",
        )
    ]
    opportunities = [
        _linked(
            request.analysis_id, "opportunity", OPPORTUNITY_TEMPLATE,
            [parts["opportunity"]], "hypothesis",
        )
    ] if structured else []
    possible_actions = [
        _linked(
            request.analysis_id, "action", ACTION_TEMPLATE,
            [event_claim, parts.get("action", hypothesis)], "hypothesis",
        )
    ]

    return BusinessInsight(
        analysis_id=request.analysis_id,
        company_id=request.company_id,
        scope=request.scope,
        role=request.role,
        news_id=request.news.news_id,
        event_summary=event_item,
        why_relevant=why_relevant,
        risks=risks,
        opportunities=opportunities,
        possible_actions=possible_actions,
        claims=claims,
        bank_position=bank_position,
        limitations=_limitations(bank_claims, graph_highlights),
        graph_highlights=graph_highlights,
        generated_at=_now(),
        llm_mode="mock",
    )




