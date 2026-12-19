"""Authenticated mapping adapters fail closed and never expose request material to agents."""

import json
from pathlib import Path

import pytest

from modules.tools import mapping_authentication as adapters
from modules.utils.redaction import register_runtime_secret


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.setattr(adapters, "_ADAPTERS", {})
    register_runtime_secret("mapping-test-secret-value")
    monkeypatch.setattr(
        adapters,
        "_request_material",
        lambda *_: {
            "url": "https://target.test/api?q=mapping-test-secret-value",
            "headers": {"Authorization": "mapping-test-secret-value"},
        },
    )


@pytest.mark.asyncio
async def test_external_adapter_uses_restricted_ephemeral_file_and_redacts_result():
    paths = []

    def run(material_file, url, inputs):
        path = Path(material_file)
        paths.append(path)
        assert path.stat().st_mode & 0o777 == 0o600
        assert json.loads(path.read_text())["headers"]["Authorization"] == "mapping-test-secret-value"
        assert url == "https://target.test/api"
        return "mapping-test-secret-value"

    adapter = adapters.MappingAuthenticationAdapter("external", run)
    adapters.register_mapping_authentication_adapter("fixture-external-mapping", adapter)
    adapters.register_mapping_authentication_adapter("fixture-external-mapping", adapter)
    result = await adapters.authenticated_mapping_tool("fixture-external-mapping", "https://target.test/api", "A")
    assert result["status"] == "completed"
    assert "mapping-test-secret-value" not in json.dumps(result)
    assert not paths[0].exists()


@pytest.mark.asyncio
async def test_browser_must_validate_selected_identity():
    calls = []

    async def validate(**kwargs):
        calls.append(kwargs)
        return False

    async def run(**kwargs):
        pytest.fail("Browser was not validated")

    adapters.register_mapping_authentication_adapter(
        "fixture-browser", adapters.MappingAuthenticationAdapter("browser", run, validate)
    )
    result = await adapters.authenticated_mapping_tool("fixture-browser", "https://target.test/api", "A")
    assert result["reason"] == "browser_context_unvalidated"
    assert calls == [{"credential_id": "A", "url": "https://target.test/api"}]


@pytest.mark.asyncio
async def test_successful_async_browser_and_external_error_cleanup():
    async def run(**kwargs):
        return kwargs["credential_id"]

    adapters.register_mapping_authentication_adapter(
        "fixture-browser-ok", adapters.MappingAuthenticationAdapter("browser", run, lambda **_: True)
    )
    result = await adapters.authenticated_mapping_tool("fixture-browser-ok", "https://target.test/api", "A")
    assert result["result"] == "A"
    paths = []

    async def broken(**kwargs):
        paths.append(Path(kwargs["material_file"]))
        raise ValueError("mapping-test-secret-value")

    adapters.register_mapping_authentication_adapter(
        "fixture-external-broken", adapters.MappingAuthenticationAdapter("external", broken)
    )
    result = await adapters.authenticated_mapping_tool("fixture-external-broken", "https://target.test/api", "A")
    assert result["reason"] == "authenticated_mapping_failed"
    assert not paths[0].exists()
    assert "mapping-test-secret-value" not in json.dumps(result)


@pytest.mark.asyncio
async def test_unknown_adapter_and_authentication_override():
    result = await adapters.authenticated_mapping_tool("missing", "https://target.test/api", "A")
    assert result["reason"] == "tool_authentication_unsupported"
    adapters.register_mapping_authentication_adapter(
        "fixture-no-override", adapters.MappingAuthenticationAdapter("external", lambda **_: None)
    )
    with pytest.raises(ValueError, match="override"):
        await adapters.authenticated_mapping_tool(
            "fixture-no-override", "https://target.test/api", "A", inputs={"headers": {"Authorization": "x"}}
        )


@pytest.mark.parametrize(
    "adapter",
    [
        adapters.MappingAuthenticationAdapter("browser", lambda: None),
        adapters.MappingAuthenticationAdapter("invalid", lambda: None),
        adapters.MappingAuthenticationAdapter("external", None),
    ],
)
def test_invalid_adapter_registration(adapter):
    with pytest.raises(ValueError):
        adapters.register_mapping_authentication_adapter("fixture-invalid", adapter)


def test_adapter_replacement_and_empty_name_are_invalid():
    first = adapters.MappingAuthenticationAdapter("external", lambda: None)
    adapters.register_mapping_authentication_adapter("fixture-no-replace", first)
    with pytest.raises(ValueError):
        adapters.register_mapping_authentication_adapter(
            "fixture-no-replace", adapters.MappingAuthenticationAdapter("external", lambda: None)
        )
    with pytest.raises(ValueError):
        adapters.register_mapping_authentication_adapter("", first)


def test_request_material_scope_validation_expiry_and_owned_query(monkeypatch):
    # Restore the real resolver shadowed by the autouse fixture.
    from importlib import reload
    from types import SimpleNamespace

    import requests

    from modules.tools import authentication as auth

    real = reload(adapters)._request_material
    monkeypatch.setattr(
        auth, "_active_record", lambda *_args, **_kwargs: (None, {"target": "https://target.test"}, "A")
    )
    monkeypatch.setattr(auth, "_operation_id", lambda: "OP")
    monkeypatch.setattr(auth, "_validate", lambda *_: True)
    monkeypatch.setattr(auth, "_prove_authenticated_context", lambda *_: True)
    monkeypatch.setattr(auth, "_expiring_authentication_material", lambda *_args, **_kwargs: False)
    context = SimpleNamespace(
        session=requests.Session(),
        headers={"Authorization": "mapping-test-secret-value"},
        params={"key": "mapping-test-secret-value"},
    )
    monkeypatch.setattr(auth, "_CONTEXTS", {("OP", "https://target.test", "A"): context})
    material = real("A", "https://target.test/api")
    assert material["headers"]["Authorization"] == "mapping-test-secret-value"
    assert material["target"] == "https://target.test"
    with pytest.raises(ValueError, match="override"):
        real("A", "https://target.test/api?key=another")
    with pytest.raises(ValueError, match="boundary"):
        real("A", "https://outside.test/api")
    monkeypatch.setattr(auth, "_expiring_authentication_material", lambda *_args, **_kwargs: True)
    with pytest.raises(ValueError, match="expiring"):
        real("A", "https://target.test/api")
    monkeypatch.setattr(auth, "_CONTEXTS", {})
    with pytest.raises(ValueError, match="refresh"):
        real("A", "https://target.test/api")


@pytest.mark.asyncio
async def test_external_options_require_typed_validation():
    adapter = adapters.MappingAuthenticationAdapter("external", lambda **kwargs: kwargs["inputs"])
    adapters.register_mapping_authentication_adapter("fixture-no-options", adapter)
    with pytest.raises(ValueError, match="declare input"):
        await adapters.authenticated_mapping_tool(
            "fixture-no-options", "https://target.test/api", "A", {"arbitrary": "args"}
        )
    adapters.register_mapping_authentication_adapter(
        "fixture-valid-options",
        adapters.MappingAuthenticationAdapter(
            "external", adapter.run, validate_inputs=lambda options: {"depth": int(options["depth"])}
        ),
    )
    result = await adapters.authenticated_mapping_tool(
        "fixture-valid-options", "https://target.test/api", "A", {"depth": "2"}
    )
    assert result["result"] == {"depth": 2}
    adapters.register_mapping_authentication_adapter(
        "fixture-invalid-options",
        adapters.MappingAuthenticationAdapter("external", adapter.run, validate_inputs=lambda _: None),
    )
    with pytest.raises(ValueError, match="return an object"):
        await adapters.authenticated_mapping_tool(
            "fixture-invalid-options", "https://target.test/api", "A", {"depth": "2"}
        )


@pytest.mark.parametrize("name", ["katana", "future-runtime-crawler"])
def test_adapter_registration_does_not_restrict_same_named_shell_command(name):
    from modules.tools.optional_tool_selection import credential_tool_names

    before = credential_tool_names()
    adapters.register_mapping_authentication_adapter(
        name, adapters.MappingAuthenticationAdapter("external", lambda **kwargs: None)
    )
    assert credential_tool_names() == before
    assert "authenticated_mapping_tool" in credential_tool_names()
