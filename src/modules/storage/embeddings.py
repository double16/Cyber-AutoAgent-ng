"""LiteLLM embeddings shared by semantic memory, technique lookup and evaluation."""

from typing import Any

import litellm
from langchain_core.embeddings import Embeddings


class LiteLLMEmbeddings(Embeddings):
    """Use request-local connection arguments for synchronous and async embeddings."""

    def __init__(self, model: str, **kwargs: Any) -> None:
        if not model.strip():
            raise ValueError("A LiteLLM embedding model is required")
        self.model = model
        self.kwargs = {key: value for key, value in kwargs.items() if value}

    @staticmethod
    def _vectors(response: Any, count: int) -> list[list[float]]:
        data = response.data if hasattr(response, "data") else response["data"]
        rows = [
            item.model_dump() if hasattr(item, "model_dump") else
            item if isinstance(item, dict) else vars(item)
            for item in data
        ]
        if count == 1 and len(rows) == 1 and "index" not in rows[0]:
            rows = [{**rows[0], "index": 0}]
        rows.sort(key=lambda item: item["index"])
        if [item["index"] for item in rows] != list(range(count)):
            raise ValueError("Embedding response does not contain one vector per input")
        vectors = [list(item["embedding"]) for item in rows]
        if any(not vector for vector in vectors):
            raise ValueError("Embedding response contains an empty vector")
        return vectors

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        response = litellm.embedding(model=self.model, input=texts, **self.kwargs)
        return self._vectors(response, len(texts))

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        response = await litellm.aembedding(model=self.model, input=texts, **self.kwargs)
        return self._vectors(response, len(texts))

    async def aembed_query(self, text: str) -> list[float]:
        return (await self.aembed_documents([text]))[0]
