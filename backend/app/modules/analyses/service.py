"""Bounded orchestration and server-owned completion source resolution."""

from concurrent.futures import ThreadPoolExecutor

from app.contracts import ActorContext, BusinessInsight, CreateAnalysis
from app.contracts.jobs import TaskError
from app.modules.access import require_company_access
from app.modules.ai.errors import EmptyNews, InsufficientContext, InvalidInsightRequest
from app.modules.ai.inputs import InsightRequest
from app.modules.analyses.mock_processor import MockAnalysisProcessor, make_request
from app.modules.analyses.processor import AnalysisExecutionContext, AnalysisProcessor
from app.modules.analyses.trace import TraceRecorder
from app.modules.analyses.tools import LiveAnalysisTools, verify_live_sources
from app.modules.analyses.live_processor import LiveAnalysisProcessor, LiveExecutionError
from app.modules.companies.service import CompanyService
from app.modules.news.feed import GroupAnalysisNotEnabled
from app.storage.analysis_runtime import AnalysisRuntimeRepository
from app.storage.news_runtime import NewsRuntimeRepository, RuntimeUnavailable


class AnalysisNotFound(Exception):
    pass


class AnalysisExecutionDisabled(Exception):
    pass


def verify_common_invariants(result: BusinessInsight, request: InsightRequest) -> BusinessInsight:
    # Dump/revalidate: Pydantic model instances can have been mutated by a caller.
    result = BusinessInsight.model_validate(result.model_dump())
    if (result.analysis_id, result.company_id, result.news_id, result.role, result.scope) != (
        request.analysis_id, request.company_id, request.news.news_id, request.role, request.scope,
    ):
        raise ValueError("Analysis identity mismatch")
    # Reject foreign source identities independently of mode-specific field checks.
    for claim in result.claims:
        for ref in claim.source_refs:
            if (ref.startswith("news:") and ref != f"news:{request.news.news_id}") or (
                ref.startswith("company:") and not ref.startswith(f"company:{request.company_id}:")
            ):
                raise ValueError("Foreign source identity")
    return result


def verify_read_sources(result: BusinessInsight, request: InsightRequest) -> BusinessInsight:
    if result.bank_position.status != "not_found" or result.graph_highlights:
        raise ValueError("Bank/graph repositories are unavailable")
    facts = {f"company:{request.company_id}:{fact.csv_field}": fact for fact in request.company_facts}
    news_ref = f"news:{request.news.news_id}"
    allowed = {news_ref, *facts}
    event = (request.news.title.strip() or (request.news.summary or "").strip()
             or request.news.body_text.strip())
    for claim in result.claims:
        if claim.kind in ("bank_analysis", "payment_fact") or not set(claim.source_refs) <= allowed:
            raise ValueError("Unresolved source")
        if claim.kind == "company_fact":
            if len(claim.source_refs) != 1 or claim.source_refs[0] not in facts:
                raise ValueError("Unconfirmed company fact")
            fact = facts[claim.source_refs[0]]
            if claim.text != f"{fact.label}: {fact.value}":
                raise ValueError("Company fact content mismatch")
        if claim.kind == "news_fact" and (
            claim.source_refs != [news_ref] or claim.text != f"Новость: {event}"
        ):
            raise ValueError("News fact content mismatch")
    return result


def verify_mock_sources(result: BusinessInsight, request: InsightRequest) -> BusinessInsight:
    if result.llm_mode != "mock":
        raise ValueError("Unsupported analysis mode")
    return verify_read_sources(result, request)


def verify_insight(result: BusinessInsight, request: InsightRequest, *,
                   expected_mode: str = "mock", sources: LiveAnalysisTools | None = None) -> BusinessInsight:
    # Structural/identity checks alone do not resolve sources.
    if result.llm_mode != expected_mode or expected_mode not in ("mock", "live"):
        raise ValueError("Analysis mode mismatch")
    result = verify_common_invariants(result, request)
    if expected_mode == "live" and sources is not None:
        return verify_live_sources(result, request, sources)
    return verify_read_sources(result, request)


def task_error(exc: Exception) -> TaskError:
    if isinstance(exc, LiveExecutionError):
        return exc.error
    code, message = {
        EmptyNews: ("news_empty", "Недостаточно текста новости"),
        InsufficientContext: ("insufficient_context", "Недостаточно подтверждённых сведений о компании"),
        InvalidInsightRequest: ("invalid_analysis_request", "Некорректные входные данные анализа"),
        RuntimeUnavailable: ("runtime_unavailable", "Хранилище анализа временно недоступно"),
    }.get(type(exc), ("analysis_execution_failed", "Не удалось выполнить или проверить анализ"))
    return TaskError(code=code, message=message)


class AnalysisService:
    def __init__(self, repository: AnalysisRuntimeRepository, news: NewsRuntimeRepository,
                 executor: ThreadPoolExecutor | None, *, processor: AnalysisProcessor | None = None,
                 execution_mode: str = "mock", tools_factory=None):
        self.repository, self.news, self.executor = repository, news, executor
        self.execution_mode = execution_mode
        self.tools_factory = tools_factory
        # Injection is internal; it does not enable execution when disabled.
        self.processor = processor if processor is not None else MockAnalysisProcessor()

    def create(self, actor: ActorContext, request: CreateAnalysis, companies: CompanyService):
        if request.scope == "group":
            raise GroupAnalysisNotEnabled
        require_company_access(actor, request.company_id)
        companies.get(actor, request.company_id)
        news = self.news.get_by_id(request.news_id)
        if news is None:
            raise AnalysisNotFound
        if self.executor is None or self.execution_mode == "disabled":
            raise AnalysisExecutionDisabled
        state = self.repository.create(actor, request, llm_mode=self.execution_mode)
        try:
            self.executor.submit(self.execute, state.analysis_id, actor.model_copy(deep=True), companies)
        except Exception:
            self.repository.finish(state.analysis_id, error=TaskError(
                code="analysis_execution_failed", message="Не удалось запустить анализ"))
            raise RuntimeUnavailable from None
        return state  # Immutable HTTP snapshot: always the originally persisted queued state.

    def execute(self, analysis_id: str, actor: ActorContext, companies: CompanyService) -> None:
        recorder = TraceRecorder(self.repository, analysis_id, task_error)
        try:
            record = self.repository.get(analysis_id, actor)
            if record is None or record.state.status != "queued":
                return
            company = companies.get(actor, record.company_id)
            news = self.news.get_by_id(record.news_id)
            if news is None:
                raise EmptyNews
            context = AnalysisExecutionContext.from_sources(analysis_id, actor, company, news)
            if record.state.llm_mode == "live":
                tools = (self.tools_factory(actor, company) if self.tools_factory is not None
                         else LiveAnalysisTools(actor, company.company_id))
                result = LiveAnalysisProcessor(self.repository.record_live_trace, tools).process(context)
            else:
                with recorder.step():
                    result = self.processor.process(context)
            with recorder.step(verification=True) as verification:
                # Resolve against freshly read, authorized sources at completion time.
                company = companies.get(actor, record.company_id)
                news = self.news.get_by_id(record.news_id)
                if news is None:
                    raise EmptyNews
                current = make_request(analysis_id, actor.role, company, news)
                result = (verify_insight(result, current, expected_mode="live", sources=tools)
                          if record.state.llm_mode == "live" else verify_insight(result, current))
                verification.source_refs = sorted({ref for claim in result.claims for ref in claim.source_refs})
            self.repository.finish(analysis_id, insight=result)
        except Exception as exc:
            error = task_error(exc)
            try:
                self.repository.finish(analysis_id, error=error)
            except Exception:
                # An unavailable disk cannot persist failure. Recovery fails the
                # unfinished task on the next successful startup; never log data.
                pass
