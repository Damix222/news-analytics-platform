"""Internal failures; HTTP exposes only fixed, server-owned messages."""


class CompanyAccessDenied(Exception):
    pass


class CompanyNotFound(Exception):
    pass


class CatalogUnavailable(Exception):
    """Adapters must translate unavailable/invalid storage into this failure."""
