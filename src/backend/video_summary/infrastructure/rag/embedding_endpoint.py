"""OpenAI-compatible embedding endpoint URL helpers."""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit


def _validate_http_endpoint(endpoint: str) -> tuple[str, str, str]:
    """Return (scheme, netloc, path) for an absolute HTTP URL."""
    uri = urlsplit(endpoint.strip())
    if (
        uri.scheme not in {"http", "https"}
        or not uri.netloc
        or uri.query
        or uri.fragment
    ):
        raise ValueError(
            "Model API endpoint must be an absolute HTTP URL without query or fragment."
        )
    return uri.scheme, uri.netloc, uri.path


def normalize_embedding_endpoint(endpoint: str) -> str:
    """Normalize a base URL or embeddings URL to ``.../embeddings``.

    Users commonly paste ``https://provider.example/v1`` from a provider's
    OpenAI-compatible documentation. The request must go to
    ``https://provider.example/v1/embeddings`` instead of the base URL.
    """
    scheme, netloc, path = _validate_http_endpoint(endpoint)
    normalized_path = path.rstrip("/")
    if normalized_path.lower().endswith("/models"):
        normalized_path = normalized_path[: -len("/models")]
    if normalized_path.lower().endswith("/embeddings"):
        final_path = normalized_path
    elif normalized_path:
        final_path = f"{normalized_path}/embeddings"
    else:
        final_path = "/v1/embeddings"
    return urlunsplit((scheme, netloc, final_path, "", ""))


def embedding_models_endpoint(endpoint: str) -> str:
    """Derive the ``/models`` endpoint from an embeddings base URL."""
    normalized = normalize_embedding_endpoint(endpoint)
    scheme, netloc, path = _validate_http_endpoint(normalized)
    base_path = path
    if base_path.lower().endswith("/embeddings"):
        base_path = base_path[: -len("/embeddings")]
    base_path = base_path.rstrip("/") or "/v1"
    return urlunsplit((scheme, netloc, f"{base_path}/models", "", ""))
