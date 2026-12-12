"""Minimal Ollama HTTP client (embeddings, chat with structured output, model list)."""
from __future__ import annotations

import logging
from typing import Any

import requests

log = logging.getLogger(__name__)


class OllamaError(Exception):
    pass


class OllamaUnavailable(OllamaError):
    """Ollama could not be reached (connection refused, timeout)."""


class OllamaClient:
    def __init__(self, base_url: str = "http://localhost:11434", timeout: float = 180.0, keep_alive: str = "30m"):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.keep_alive = keep_alive
        self.session = requests.Session()
        # Never send localhost traffic through a VPN/system proxy.
        self.session.trust_env = False

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            resp = self.session.post(f"{self.base_url}{path}", json=payload, timeout=self.timeout)
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise OllamaUnavailable(f"{type(exc).__name__} ({_short(exc)})") from exc
        if resp.status_code == 404 and "not found" in resp.text.lower():
            raise OllamaError(f"model not found: {resp.text[:200]}")
        if resp.status_code >= 400:
            raise OllamaError(f"Ollama {path} HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            return resp.json()
        except ValueError as exc:
            raise OllamaError(f"Ollama returned non-JSON: {resp.text[:200]}") from exc

    def list_models(self) -> list[str]:
        try:
            resp = self.session.get(f"{self.base_url}/api/tags", timeout=10)
            resp.raise_for_status()
        except (requests.ConnectionError, requests.Timeout) as exc:
            raise OllamaUnavailable(f"{type(exc).__name__} ({_short(exc)})") from exc
        except requests.HTTPError as exc:
            raise OllamaError(str(exc)) from exc
        return [m.get("name", "") for m in resp.json().get("models", [])]

    def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        data = self._post("/api/embed", {"model": model, "input": texts, "keep_alive": self.keep_alive})
        vectors = data.get("embeddings")
        if not isinstance(vectors, list) or len(vectors) != len(texts):
            raise OllamaError("unexpected /api/embed response")
        return vectors

    def chat(
        self,
        model: str,
        messages: list[dict[str, str]],
        schema: dict[str, Any] | None = None,
        options: dict[str, Any] | None = None,
    ) -> str:
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "keep_alive": self.keep_alive,
            "options": options or {},
            # A JSON schema constrains decoding (Ollama >= 0.5); "json" is the older mode.
            "format": schema if schema is not None else "json",
        }
        data = self._post("/api/chat", payload)
        return (data.get("message") or {}).get("content", "")


def _short(exc: Exception) -> str:
    text = str(exc)
    if "Connection refused" in text or "Errno 61" in text or "10061" in text:
        return "connection refused - is Ollama running?"
    return text[:120]


def model_present(wanted: str, available: list[str]) -> bool:
    def norm(name: str) -> str:
        return name if ":" in name else f"{name}:latest"

    return norm(wanted) in {norm(a) for a in available}
