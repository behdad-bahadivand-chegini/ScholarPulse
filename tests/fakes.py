"""Test doubles: a controllable embedder and a fake Ollama client."""
from __future__ import annotations

import json
import math

from scholarpulse.ollama import OllamaUnavailable

TOPICS = ["agent", "protein", "vision", "speech", "chip", "quantum", "database", "review"]


class TopicEmbedder:
    """Vector = counts of topic words (plus a tiny 'other' component).

    Texts about the same topic have cosine ~1, different topics ~0, which
    makes thresholds in tests easy to reason about."""

    model_name = "fake:topics"

    def __init__(self):
        self.calls = 0

    def _vec(self, text: str):
        t = text.lower()
        v = [float(t.count(w)) for w in TOPICS] + [0.05]
        n = math.sqrt(sum(x * x for x in v))
        return [x / n for x in v]

    def embed_documents(self, texts):
        self.calls += 1
        return [self._vec(x) for x in texts]

    def embed_queries(self, texts):
        return [self._vec(x) for x in texts]


class FakeOllama:
    """Implements the OllamaClient methods used by the judge and health check."""

    def __init__(self, responses=None, models=("qwen2.5:7b", "nomic-embed-text:latest"), down=False):
        self.responses = list(responses or [])
        self.models = list(models)
        self.down = down
        self.chat_calls: list[dict] = []

    def list_models(self):
        if self.down:
            raise OllamaUnavailable("down")
        return self.models

    def chat(self, model, messages, schema=None, options=None):
        if self.down:
            raise OllamaUnavailable("down")
        self.chat_calls.append({"model": model, "messages": messages, "schema": schema})
        if not self.responses:
            return json.dumps({"score": 7, "urgent": False, "category": "paper",
                               "reason": "Relevant to your work.", "summary": "A summary."})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r if isinstance(r, str) else json.dumps(r)

    def embed(self, model, texts):
        if self.down:
            raise OllamaUnavailable("down")
        return TopicEmbedder().embed_documents(texts)
