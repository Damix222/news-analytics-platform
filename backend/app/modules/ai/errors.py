"""Internal AI failures; HTTP mapping is the backend owner's responsibility.
Messages are fixed and contain no user data, prompts or secrets so that a
future API layer can expose them without leaking internals.
"""
class InvalidInsightRequest(Exception):
    """The caller supplied structurally unusable input (empty IDs, bad role...)."""
class EmptyNews(Exception):
    """The news item carries neither a title nor a description; nothing to analyse."""
class InsufficientContext(Exception):
    """The request is valid but too little data exists to build any claim.
    Callers should surface this as an explicit "not enough information" state
    rather than letting the model fill the gap with invented content.
    """
class LLMProviderError(Exception):
    """The LLM provider failed and no controlled fallback is permitted.
    Raised in live mode when the organizer API is unreachable, unauthorised,
    rate-limited or returns an unusable response. The caller maps this to a
    TaskError; it must not silently degrade to a mock insight.
    """
