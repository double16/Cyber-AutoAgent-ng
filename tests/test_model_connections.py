"""Independent model transport and embedding contract tests."""

from unittest.mock import AsyncMock, Mock

import pytest

from modules.config.connections import connection_args
from modules.config.manager import ConfigManager
from modules.storage import embeddings, qdrant


class Reader(dict):
    pass


def test_connection_args_are_isolated_and_preserve_base_path():
    reader = Reader(CYBER_AGENT_LLM_API_BASE="http://127.0.0.1:10100/inference/v1",
                    CYBER_AGENT_LLM_API_KEY="chat", CYBER_AGENT_EMBEDDING_API_KEY="embed")
    assert connection_args(reader, "LLM") == {
        "api_base": reader["CYBER_AGENT_LLM_API_BASE"], "api_key": "chat",
    }
    assert connection_args(reader, "EMBEDDING") == {"api_key": "embed"}
    assert connection_args({}, "LLM") == {}


@pytest.mark.parametrize("base", [
    "file:///tmp/model", "http://", "http://secret@localhost", "https://host/?key=secret",
    "https://host/#fragment", "http://host:invalid", "http://host:0",
])
def test_invalid_connection_base_does_not_expose_secrets(base):
    with pytest.raises(ValueError, match="LLM API base") as error:
        connection_args({"CYBER_AGENT_LLM_API_BASE": base}, "LLM")
    assert base not in str(error.value)


def test_config_resolves_embedding_provider_independently(monkeypatch):
    monkeypatch.setenv("CYBER_AGENT_LLM_MODEL", "openai/custom")
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_MODEL", "mxbai-embed-large:latest")
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_DIMENSIONS", "1024")
    monkeypatch.setenv("OLLAMA_HOST", "http://localhost:11434")
    manager = ConfigManager()
    config = manager.get_qdrant_memory_config("litellm")
    assert config["embedding_provider"] == "ollama"
    assert config["embedding_model"] == "mxbai-embed-large:latest"
    assert config["embedding_dimensions"] == 1024
    assert config["ollama_base_url"] == "http://localhost:11434"
    assert manager.get_model_id("litellm") == "openai/custom"


@pytest.mark.parametrize("value", ["0", "-2", "1.5", "invalid"])
def test_invalid_dimensions_rejected(monkeypatch, value):
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_DIMENSIONS", value)
    with pytest.raises(ValueError, match="positive integer"):
        ConfigManager().get_embedding_config("bedrock")


def test_embedding_factory_rejects_unknown_provider_and_missing_model():
    with pytest.raises(ValueError, match="Unsupported embedding provider"):
        qdrant.build_embeddings({"embedding_provider": "typo"}, {})
    with pytest.raises(ValueError, match="model is required"):
        qdrant.build_embeddings({"embedding_provider": "litellm"}, {})


def test_embedding_factory_passes_only_embedding_credentials():
    constructor = Mock()
    qdrant.build_embeddings({
        "embedding_provider": "litellm", "embedding_model": "ollama/embed",
        "embedding_api_base": "http://localhost:11434", "embedding_api_key": "embed-key",
        "llm_api_key": "chat-key",
    }, {"litellm": constructor})
    constructor.assert_called_once_with("ollama/embed", api_base="http://localhost:11434", api_key="embed-key")


def response():
    return {"data": [{"index": 1, "embedding": [2.0]}, {"index": 0, "embedding": [1.0]}]}


def test_embeddings_batch_order_and_empty_input(monkeypatch):
    call = Mock(return_value=response())
    monkeypatch.setattr(embeddings.litellm, "embedding", call)
    adapter = embeddings.LiteLLMEmbeddings("ollama/embed", api_base="http://localhost:11434")
    assert adapter.embed_documents(["a", "b"]) == [[1.0], [2.0]]
    call.assert_called_once_with(model="ollama/embed", input=["a", "b"], api_base="http://localhost:11434")
    assert adapter.embed_documents([]) == []
    call.return_value = {"data": [{"index": 0, "embedding": [3.0]}]}
    assert adapter.embed_query("c") == [3.0]


@pytest.mark.asyncio
async def test_async_embeddings_use_async_client(monkeypatch):
    call = AsyncMock(return_value=response())
    monkeypatch.setattr(embeddings.litellm, "aembedding", call)
    adapter = embeddings.LiteLLMEmbeddings("ollama/embed")
    assert await adapter.aembed_documents(["a", "b"]) == [[1.0], [2.0]]
    assert await adapter.aembed_documents([]) == []
    call.return_value = {"data": [{"index": 0, "embedding": [3.0]}]}
    assert await adapter.aembed_query("c") == [3.0]


def test_embedding_adapter_validates_response_and_propagates_failure(monkeypatch):
    with pytest.raises(ValueError, match="model is required"):
        embeddings.LiteLLMEmbeddings("")
    adapter = embeddings.LiteLLMEmbeddings("ollama/embed")
    for data in [[], [{"index": 1, "embedding": [1]}], [{"index": 0, "embedding": []}]]:
        monkeypatch.setattr(embeddings.litellm, "embedding", Mock(return_value={"data": data}))
        with pytest.raises(ValueError):
            adapter.embed_query("a")
    monkeypatch.setattr(embeddings.litellm, "embedding", Mock(side_effect=ConnectionError("unavailable")))
    with pytest.raises(ConnectionError):
        adapter.embed_query("a")


def test_native_ollama_embedding_endpoint_can_differ_from_chat():
    constructor = Mock()
    qdrant.build_embeddings({
        "embedding_provider": "ollama", "embedding_model": "embed",
        "embedding_api_base": "http://embedding-host:11434",
        "ollama_base_url": "http://chat-host:11434",
    }, {"ollama": constructor})
    assert constructor.call_args.kwargs["base_url"] == "http://embedding-host:11434"


def test_real_litellm_response_object(monkeypatch):
    from litellm.types.utils import EmbeddingResponse

    response = EmbeddingResponse(
        model="ollama/embed", data=[{"index": 0, "embedding": [0.1, 0.2], "object": "embedding"}],
        usage={"prompt_tokens": 1, "total_tokens": 1},
    )
    monkeypatch.setattr(embeddings.litellm, "embedding", Mock(return_value=response))
    assert embeddings.LiteLLMEmbeddings("ollama/embed").embed_query("a") == [0.1, 0.2]


def test_full_configuration_keeps_all_chat_roles_on_chat_provider(monkeypatch):
    from modules.config.system.validation import validate_litellm_requirements

    monkeypatch.setenv("CYBER_AGENT_LLM_MODEL", "openai/custom-local")
    monkeypatch.setenv("CYBER_AGENT_LLM_API_KEY", "chat-fixture")
    monkeypatch.setenv("CYBER_AGENT_LLM_API_BASE", "http://127.0.0.1:10100/inference/v1")
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_PROVIDER", "litellm")
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_MODEL", "ollama/mxbai-embed-large:latest")
    monkeypatch.setenv("CYBER_AGENT_EMBEDDING_API_BASE", "http://127.0.0.1:11434")
    monkeypatch.setenv("CYBER_PROMPT_LIMIT_FORCE", "48000")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    manager = ConfigManager()
    validate_litellm_requirements(manager.env, "openai/custom-local")
    config = manager.get_server_config("litellm")
    assert config.llm.model_id == "openai/custom-local"
    assert config.memory.llm.model_id == "openai/custom-local"
    assert config.evaluation.llm.model_id == "openai/custom-local"
    assert config.swarm.llm.model_id == "openai/custom-local"
    assert config.embedding.api_base == "http://127.0.0.1:11434"
    assert config.embedding.dimensions == 1024
    assert config.embedding.api_key is None
