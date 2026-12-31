from typing import Literal

from app.contracts.common import PublicDTO

AnalysisExecutionMode = Literal["disabled", "mock", "live"]


class Capabilities(PublicDTO):
    """What the server can do right now; never keys, provider URLs or model ids."""

    analysis_execution_mode: AnalysisExecutionMode
