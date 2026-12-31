"""Deterministic insight construction for the AI module (no HTTP routes, no network).

The module never invents sources: every Claim it emits is derived from data the
caller actually supplied. LLM adapters and orchestration live alongside the
deterministic builder and stay unit-testable without keys or quotas.
"""

from app.modules.ai.builder import build_insight
from app.modules.ai.errors import (
    EmptyNews,
    InsufficientContext,
    InvalidInsightRequest,
    LLMProviderError,
)
from app.modules.ai.inputs import CompanyFact, NewsInput, InsightRequest
from app.modules.ai.llm_provider import (
    DEFAULT_MODEL,
    OrganizerLLMProvider,
    build_provider_from_env,
)
from app.modules.ai.orchestrator import (
    MAX_EVIDENCE_CHECKS,
    AnalysisResult,
    AnalysisTools,
    run_analysis,
)

__all__ = [
    "AnalysisResult",
    "AnalysisTools",
    "CompanyFact",
    "DEFAULT_MODEL",
    "EmptyNews",
    "InsufficientContext",
    "InsightRequest",
    "InvalidInsightRequest",
    "LLMProviderError",
    "MAX_EVIDENCE_CHECKS",
    "NewsInput",
    "OrganizerLLMProvider",
    "build_insight",
    "build_provider_from_env",
    "run_analysis",
]

