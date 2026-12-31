"""Internal failures; HTTP exposes only fixed, server-owned messages."""


class QuestionAnalysisNotFound(Exception):
    pass


class AnalysisAccessDenied(Exception):
    """The analysis exists but belongs to another actor or role."""


class AnalysisNotCompleted(Exception):
    pass


class QuestionQueueFull(Exception):
    pass
