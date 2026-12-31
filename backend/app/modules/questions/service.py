"""Asynchronous lifecycle of a clarifying question: queued → running → completed/failed."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from app.contracts import ActorContext, CreateQuestion, QuestionStatus
from app.contracts.jobs import TaskError
from app.modules.ai import llm_provider
from app.modules.ai.errors import LLMProviderError
from app.modules.analyses.service import AnalysisExecutionDisabled
from app.modules.questions.answer import MAX_TOKENS, QuestionAnswerError, build_messages, validate_answer
from app.modules.questions.errors import AnalysisNotCompleted
from app.modules.questions.repository import QuestionRepository
from app.storage.analysis_runtime import AnalysisRuntimeRepository
from app.storage.news_runtime import RuntimeUnavailable


def provider_error(exc: LLMProviderError) -> TaskError:
    # Provider messages are fixed strings without secrets; only their class is exposed.
    text = str(exc)
    if "(429)" in text:
        return TaskError(code="llm_quota_exhausted", message="Исчерпан лимит запросов к LLM")
    if "truncated" in text or "no usable content" in text:
        return TaskError(code="llm_unusable_answer", message="LLM вернула непригодный ответ")
    return TaskError(code="llm_error", message="LLM не ответила")


class QuestionService:
    def __init__(self, repository: QuestionRepository, analyses: AnalysisRuntimeRepository,
                 executor: ThreadPoolExecutor | None, *, execution_mode: str = "disabled",
                 provider_factory: Callable[[], object] | None = None):
        self.repository, self.analyses, self.executor = repository, analyses, executor
        self.execution_mode = execution_mode
        self.provider_factory = provider_factory

    def create(self, actor: ActorContext, analysis_id: str, body: CreateQuestion) -> QuestionStatus:
        record = self.repository.analysis(analysis_id, actor)
        if record.state.status != "completed":
            raise AnalysisNotCompleted
        # Only a real LLM answers: no stub replaces it in mock or disabled mode.
        if self.executor is None or self.execution_mode != "live":
            raise AnalysisExecutionDisabled
        state = self.repository.create(analysis_id, actor, body.question)
        try:
            self.executor.submit(self.execute, state.question_id, analysis_id, actor.model_copy(deep=True))
        except Exception:
            self.repository.finish(state.question_id, error=TaskError(
                code="question_execution_failed", message="Не удалось запустить ответ"))
            raise RuntimeUnavailable from None
        return state

    def execute(self, question_id: str, analysis_id: str, actor: ActorContext) -> None:
        try:
            if not self.repository.start(question_id):
                return
            # Context is re-read under the same authorization: only THIS analysis of THIS actor.
            record = self.repository.analysis(analysis_id, actor)
            question = self.repository.get(analysis_id, question_id, actor)
            insight = record.state.insight
            if question is None or insight is None:
                raise RuntimeUnavailable
            try:
                # Resolved at call time: the LLM_* configuration lives only in the backend env.
                provider = (self.provider_factory or llm_provider.build_provider_from_env)()
            except Exception:
                raise QuestionAnswerError("llm_error", "Invalid LLM configuration") from None
            try:
                raw = provider.complete(build_messages(insight, question.question),
                                        max_tokens=MAX_TOKENS, temperature=0.0)
            except LLMProviderError as exc:
                self.repository.finish(question_id, error=provider_error(exc))
                return
            except Exception:
                raise QuestionAnswerError("llm_error", "LLM не ответила") from None
            if not isinstance(raw, str):
                raise QuestionAnswerError("llm_unusable_answer", "LLM вернула непригодный ответ")
            result = validate_answer(raw, insight, question=question.question)
            self.repository.finish(question_id, answer=result.answer, claim_refs=result.claim_refs)
        except Exception as exc:
            error = exc.error if isinstance(exc, QuestionAnswerError) else TaskError(
                code="question_execution_failed", message="Не удалось подготовить ответ")
            try:
                self.repository.finish(question_id, error=error)
            except Exception:
                pass  # Startup recovery fails the unfinished question; never log data.
