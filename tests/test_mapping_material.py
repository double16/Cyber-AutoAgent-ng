"""Runtime-selected discovery tools consume authorized task-local material without adapters."""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import requests
from mcp.types import Tool as MCPTool
from strands.tools.mcp.mcp_agent_tool import MCPAgentTool

from modules.tools import authentication as auth
from modules.tools import mapping_material as material
from modules.utils import task_resources


@pytest.fixture
def context(monkeypatch):
    session = requests.Session()
    session.cookies.set("session", "fixture-cookie-secret", domain="target.test", path="/")
    session.cookies.set("other", "unrelated-cookie-secret", domain="outside.test", path="/")
    ctx = SimpleNamespace(session=session, headers={"Authorization": "Bearer fixture-header-secret"},
                          params={"access": "fixture-query-secret"})
    owner = SimpleNamespace(task_uid="task-A")
    monkeypatch.setattr(auth, "_active_record", lambda *_args, **_kwargs: (
        owner, {"target": "https://target.test"}, "credential-A",
    ))
    monkeypatch.setattr(auth, "_operation_id", lambda: "OP")
    monkeypatch.setattr(auth, "_CONTEXTS", {("OP", "https://target.test", "credential-A"): ctx})
    monkeypatch.setattr(auth, "_validate", lambda *_: True)
    monkeypatch.setattr(auth, "_prove_authenticated_context", lambda *_: True)
    monkeypatch.setattr(auth, "_expiring_authentication_material", lambda *_a, **_k: False)
    store = Mock()
    monkeypatch.setattr(auth, "_get_database_store", lambda: store)
    with task_resources.task_resource_scope():
        yield owner, ctx, store


def prepare():
    return material.prepare_mapping_authentication("https://target.test/account", "credential-A")


def test_private_files_scoped_cookie_and_cleanup(context):
    with task_resources.task_resource_scope():
        result = prepare()
    # Nested scopes must not delete material still needed by the enclosing executor.
    paths = [Path(path) for path in result["files"].values()]
    assert all(path.exists() for path in paths)
    assert paths[0].parent.stat().st_mode & 0o777 == 0o700
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in paths)
    values = json.loads(Path(result["files"]["request_json"]).read_text())
    assert values["headers"]["Authorization"] == "Bearer fixture-header-secret"
    assert values["cookie"] == "session=fixture-cookie-secret"
    assert values["params"] == {"access": "fixture-query-secret"}
    assert "unrelated-cookie-secret" not in json.dumps(values)
    assert "fixture-header-secret" not in json.dumps(result)
    material.invalidate_mapping_material("different")
    assert paths[0].exists()
    material.invalidate_mapping_material("credential-A")
    assert not any(path.exists() for path in paths)
    with pytest.raises(ValueError, match="expired"):
        material._resolve(result["material_ref"])


@pytest.mark.parametrize("failure", [RuntimeError, asyncio.CancelledError])
def test_scope_cleans_all_files_on_exception(context, failure):
    paths = []
    # Use a genuinely separate scope, rather than the fixture's nested scope.
    token = task_resources._resources.set(None)
    try:
        with pytest.raises(failure), task_resources.task_resource_scope():
            result = prepare()
            paths = [Path(path) for path in result["files"].values()]
            paths[0].parent.joinpath("derived-config").write_text("private")
            raise failure()
        assert not any(path.exists() for path in paths)
    finally:
        task_resources._resources.reset(token)


def test_requires_scope_and_validated_authorized_identity(context, monkeypatch):
    token = task_resources._resources.set(None)
    try:
        with pytest.raises(ValueError, match="execution scope"):
            prepare()
    finally:
        task_resources._resources.reset(token)
    with pytest.raises(ValueError, match="boundary"):
        material.prepare_mapping_authentication("https://outside.test", "credential-A")
    monkeypatch.setattr(auth, "_active_record", Mock(side_effect=ValueError("not authorized")))
    with pytest.raises(ValueError, match="not authorized"):
        prepare()


@pytest.mark.parametrize("change", ["task", "context", "expired", "invalid"])
def test_rejects_changed_or_expired_material(context, monkeypatch, change):
    owner, ctx, _store = context
    result = prepare()
    if change == "task":
        owner.task_uid = "task-B"
    elif change == "context":
        ctx.headers["Authorization"] = "new-secret"
    elif change == "expired":
        monkeypatch.setattr(auth, "_expiring_authentication_material", lambda *_a, **_k: True)
    else:
        monkeypatch.setattr(auth, "_validate", lambda *_: False)
    with pytest.raises(ValueError):
        material._resolve(result["material_ref"])
    assert not Path(result["files"]["request_json"]).exists()


def test_reprepare_invalidates_previous_reference(context):
    first = prepare()
    second = prepare()
    assert not Path(first["files"]["headers"]).exists()
    assert material._resolve(second["material_ref"]).credential_id == "credential-A"


def test_prepare_file_error_cleans_up(context, monkeypatch, tmp_path):
    directory = tmp_path / "handoff"
    directory.mkdir()
    fake = SimpleNamespace(name=str(directory), cleanup=Mock())
    monkeypatch.setattr(material.tempfile, "TemporaryDirectory", lambda **_: fake)
    monkeypatch.setattr(material.os, "fdopen", Mock(side_effect=OSError("write failed")))
    # Fail before opening a file descriptor instead.
    monkeypatch.setattr(material.os, "open", Mock(side_effect=OSError("write failed")))
    with pytest.raises(OSError):
        prepare()
    fake.cleanup.assert_called_once()


@pytest.mark.parametrize("inputs,bindings", [
    ({}, {}), ({"a": None}, {"a": "/cookie"}),
    ({"a": None}, {"/a": "/bad~2pointer"}),
    ({"a": None}, {"/a": "/missing"}), ({}, {"/missing": "/cookie"}),
    ({"a": None}, {"/a/b": "/cookie"}),
    ({"a": [None]}, {"/a/-1": "/cookie"}), ({"a": [None]}, {"/a/00": "/cookie"}),
    ({"a": [None]}, {"/a/4": "/cookie"}),
    ({"a": {}}, {"/a": "/headers", "/a/b": "/cookie"}),
    ({"a": {"b": None}}, {"/a/b": "/cookie", "/a": "/headers"}),
])
def test_invalid_bindings(inputs, bindings):
    with pytest.raises((ValueError, KeyError, IndexError)):
        material._bound_inputs(inputs, bindings, {"cookie": "secret", "headers": {}})


def test_bindings_arrays_escaping_and_no_input_mutation():
    inputs = {"headers": [None], "a/b": {"~": None}}
    bindings = {"/headers/0": "/cookie", "/a~1b/~0": "/headers"}
    assert material._bound_inputs(inputs, bindings, {"cookie": "secret", "headers": {"X": "value"}}) == {
        "headers": ["secret"], "a/b": {"~": {"X": "value"}},
    }
    assert inputs["headers"] == [None]


def mcp_context(client):
    schema = {"type": "object", "properties": {
        "url": {"type": "string"}, "headers": {"type": "object", "additionalProperties": {"type": "string"}},
    }, "required": ["url", "headers"], "additionalProperties": False}
    selected = MCPAgentTool(MCPTool(name="new-runtime-crawler", inputSchema=schema), client)
    return SimpleNamespace(agent=SimpleNamespace(tool_registry=SimpleNamespace(registry={selected.tool_name: selected})),
                           invocation_state={})


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["success", "error", "exception", "schema", "no_result"])
async def test_runtime_mcp_injection_and_failures(context, mode):
    result = prepare()
    calls = []

    async def call_tool_async(**kwargs):
        calls.append(kwargs)
        assert kwargs["arguments"]["headers"]["Authorization"] == "Bearer fixture-header-secret"
        assert kwargs["arguments"]["headers"]["Cookie"] == "session=fixture-cookie-secret"
        assert "fixture-query-secret" in kwargs["arguments"]["url"]
        if mode == "exception":
            raise RuntimeError("fixture-cookie-secret")
        return {"status": "error" if mode == "error" else "success", "content": [
            {"text": "fixture-header-secret fixture-cookie-secret fixture-query-secret"},
        ], "toolUseId": kwargs["tool_use_id"]}

    tool_ctx = mcp_context(SimpleNamespace(call_tool_async=call_tool_async))
    if mode == "no_result":
        async def empty(*_args, **_kwargs):
            if False:
                yield None
        tool_ctx.agent.tool_registry.registry["new-runtime-crawler"].stream = empty
    inputs = {"url": None, "headers": None}
    if mode == "schema":
        inputs["unexpected"] = True
    output = await material.invoke_authenticated_tool(
        "new-runtime-crawler", inputs, result["material_ref"], {"/url": "/url", "/headers": "/headers"}, tool_ctx,
    )
    assert output["status"] == ("success" if mode == "success" else "error")
    for secret in ("fixture-header-secret", "fixture-cookie-secret", "fixture-query-secret"):
        assert secret not in json.dumps(output)
    assert inputs["headers"] is None
    store = context[2]
    if mode == "schema":
        assert not calls
        store.record_credential_usage.assert_not_called()
    else:
        store.record_credential_usage.assert_called_once_with(
            "OP", "credential-A", task_uid="task-A", outcome="succeeded" if mode == "success" else "failed",
        )


@pytest.mark.asyncio
async def test_missing_tool_and_recursion(context):
    result = prepare()
    tool_ctx = mcp_context(None)
    for name in ("not-available", "invoke_authenticated_tool", "prepare_mapping_authentication"):
        with pytest.raises(ValueError):
            await material.invoke_authenticated_tool(name, {}, result["material_ref"], {}, tool_ctx)
    token = material._invoking.set(True)
    try:
        with pytest.raises(ValueError, match="Recursive"):
            await material.invoke_authenticated_tool("new-runtime-crawler", {}, result["material_ref"], {}, tool_ctx)
    finally:
        material._invoking.reset(token)


@pytest.mark.asyncio
async def test_runtime_native_tool_uses_actual_schema(context):
    from strands import tool

    @tool
    def late_tool(headers: dict, path: str) -> str:
        """Runtime fixture."""
        assert headers["Authorization"] == "Bearer fixture-header-secret"
        return path

    tool_ctx = SimpleNamespace(agent=SimpleNamespace(tool_registry=SimpleNamespace(registry={"late_tool": late_tool})),
                               invocation_state={})
    result = prepare()
    output = await material.invoke_authenticated_tool(
        "late_tool", {"headers": None, "path": "/account"}, result["material_ref"], {"/headers": "/headers"}, tool_ctx,
    )
    assert output["status"] == "success"
    assert output["invoked_tool"] == "late_tool"


@pytest.mark.asyncio
async def test_file_handoff_crawls_authenticated_only_profile(context, monkeypatch, tmp_path):
    import shlex
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from modules.tools.shell import shell

    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            authenticated = (self.headers.get("Authorization") == "Bearer fixture-header-secret"
                             and self.headers.get("Cookie") == "session=fixture-cookie-secret")
            seen.append((self.path, authenticated))
            body = (b'<a href="/profile">Profile</a>' if authenticated else b'<a href="/login">Login</a>')
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    target = f"http://127.0.0.1:{server.server_port}"
    owner, ctx, _store = context
    ctx.session.cookies.clear()
    ctx.session.cookies.set("session", "fixture-cookie-secret", domain="127.0.0.1", path="/")
    monkeypatch.setattr(auth, "_active_record", lambda *_a, **_k: (owner, {"target": target}, "credential-A"))
    monkeypatch.setattr(auth, "_CONTEXTS", {("OP", target, "credential-A"): ctx})
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    try:
        exported = material.prepare_mapping_authentication(target, "credential-A")
        directory = Path(exported["files"]["request_json"]).parent
        crawler = tmp_path / "new_user_crawler.py"
        crawler.write_text("""import argparse
import re
from urllib.request import Request, urlopen
from urllib.parse import urljoin
p = argparse.ArgumentParser()
p.add_argument("url")
p.add_argument("-H", action="append", default=[])
p.add_argument("--cookie", default="")
a = p.parse_args()
headers = dict(line.split(": ", 1) for line in a.H)
if a.cookie:
    headers["Cookie"] = a.cookie
with urlopen(Request(a.url, headers=headers), timeout=5) as response:
    page = response.read().decode()
for path in re.findall('href="([^"]+)"', page):
    url = urljoin(a.url, path)
    with urlopen(Request(url, headers=headers), timeout=5) as response:
        response.read()
    print(url)
""")
        runner = directory / "configure.py"
        runner.write_text("""import json
import subprocess
import sys
from pathlib import Path
values = json.loads(Path(sys.argv[1]).read_text())
command = [sys.executable, sys.argv[2], values["url"]]
for name, value in values["headers"].items():
    if name.lower() != "cookie":
        command.extend(["-H", f"{name}: {value}"])
command.extend(["--cookie", values["cookie"]])
subprocess.run(command, check=True)
""")
        runner.chmod(0o600)
        command = shlex.join([sys.executable, str(runner), exported["files"]["request_json"], str(crawler)])
        assert "fixture-header-secret" not in command
        output = shell(command, work_dir=str(tmp_path), timeout=15)
        assert output["status"] == "success"
        assert ("/profile", True) in seen
        seen.clear()
        anonymous = shell(shlex.join([sys.executable, str(crawler), target]), work_dir=str(tmp_path), timeout=15)
        assert anonymous["status"] == "success"
        assert ("/login", False) in seen
        assert not any(path == "/profile" for path, _authenticated in seen)
        # The output conversion retains discovery provenance without exporting private configuration.
        assert material._resolve(exported["material_ref"]).owner == ("OP", "task-A")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_exports_known_expiry_and_scopes_cookie_paths(context):
    _owner, ctx, _store = context
    ctx.session.cookies.set("scoped", "only-profile-secret", domain="target.test", path="/profile", expires=2000000000)
    result = prepare()
    assert result["expires_at"] is None
    assert "only-profile-secret" not in Path(result["files"]["request_json"]).read_text()
    selected = material.prepare_mapping_authentication("https://target.test/profile", "credential-A")
    assert selected["expires_at"] == 2000000000
    assert "only-profile-secret" in Path(selected["files"]["cookie"]).read_text()


@pytest.mark.asyncio
async def test_actual_invocation_is_recorded_in_controller_journal(context):
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    async def call_tool_async(**kwargs):
        return {"status": "success", "content": [{"text": "Saved artifact:artifacts/crawl.json"}],
                "toolUseId": kwargs["tool_use_id"]}

    tool_ctx = mcp_context(SimpleNamespace(call_tool_async=call_tool_async))
    journal = ToolOutcomeJournal()
    tool_ctx.agent.callback_handler = SimpleNamespace(tool_outcome_journal=journal)
    result = prepare()
    output = await material.invoke_authenticated_tool(
        "new-runtime-crawler", {"url": None, "headers": None}, result["material_ref"],
        {"/url": "/url", "/headers": "/headers"}, tool_ctx,
    )
    assert output["status"] == "success"
    entries = journal.entries()
    assert len(entries) == 1
    assert entries[0].tool_name == "new-runtime-crawler"
    assert entries[0].success
    identity = entries[0].invocation_context["authentication"][0]
    assert identity["credential_id"] == "credential-A"
    assert "secret" not in json.dumps(identity)
    assert "artifact:artifacts/crawl.json" in entries[0].artifact_refs
    assert entries[0].structured_input["headers"]["Cookie"] == "session=fixture-cookie-secret"
    assert context[2].record_credential_usage.call_count == 1


def test_cookie_only_context_cannot_silently_fetch_outside_cookie_path(context):
    _owner, ctx, _store = context
    ctx.headers.clear()
    ctx.params.clear()
    ctx.session.cookies.clear()
    ctx.session.cookies.set("profile", "profile-only-secret", domain="target.test", path="/profile")
    with pytest.raises(ValueError, match="does not apply"):
        prepare()
    result = material.prepare_mapping_authentication("https://target.test/profile", "credential-A")
    assert "profile-only-secret" in Path(result["files"]["cookie"]).read_text()


def test_runtime_schema_and_secret_free_field_metadata(context):
    handoff = prepare()
    assert "Authorization" in handoff["header_names"]
    assert "Cookie" in handoff["header_names"]
    assert handoff["cookie_names"] == ["session"]
    assert handoff["query_parameter_names"] == ["access"]
    assert material._resolve(handoff["material_ref"]).values["cookies"] == {"session": "fixture-cookie-secret"}
    schema = material.invoke_authenticated_tool.tool_spec["inputSchema"]["json"]
    assert "tool_context" not in schema["properties"]
    assert {"tool_name", "inputs", "material_ref", "bindings"}.issubset(schema["properties"])


def test_material_secrets_are_redacted_at_ui_log_and_report_boundaries(context, tmp_path):
    import io

    from modules.config.system.environment import TeeOutput
    from modules.handlers.react.hooks import ReactHooks
    from modules.handlers.report_generator import _write_redacted_report_json, _write_redacted_report_text
    from modules.utils.redaction import redact_text

    _owner, ctx, _store = context
    ctx.params["access"] = "query secret&with=encoding"
    ctx.session.cookies.set("quoted", '"quoted cookie secret"', domain="target.test", path="/")
    handoff = prepare()
    raw = Path(handoff["files"]["request_json"]).read_text()
    values = json.loads(raw)
    assert "query secret&with=encoding" in raw
    assert "query+secret%26with%3Dencoding" in values["url"]
    assert "query+secret%26with%3Dencoding" not in redact_text(values["url"])
    emitter = Mock()
    hooks = ReactHooks(emitter=emitter)
    hooks._on_before_tool(SimpleNamespace(tool_use={"name": "external", "toolUseId": "one", "input": values}))
    assert emitter.emit.called
    logged = tmp_path / "run.log"
    tee = TeeOutput(io.StringIO(), str(logged))
    tee.write(raw + "\n")
    tee.close()
    markdown, report = tmp_path / "report.md", tmp_path / "report.json"
    _write_redacted_report_text(str(markdown), raw)
    _write_redacted_report_json(str(report), values)
    outputs = [json.dumps(emitter.emit.call_args_list, default=str), logged.read_text(), markdown.read_text(),
               report.read_text()]
    for output in outputs:
        for secret in ("fixture-header-secret", "fixture-cookie-secret", "query secret&with=encoding",
                       "query+secret%26with%3Dencoding", "quoted cookie secret"):
            assert secret not in output


def test_multiple_paths_retain_independent_handoffs_until_refresh(context):
    first = prepare()
    second = material.prepare_mapping_authentication("https://target.test/profile", "credential-A")
    assert Path(first["files"]["headers"]).exists()
    assert material._resolve(first["material_ref"]).url == "https://target.test/account"
    assert material._resolve(second["material_ref"]).url == "https://target.test/profile"
    material.invalidate_mapping_material("credential-A")
    assert not Path(first["files"]["headers"]).exists()
    assert not Path(second["files"]["headers"]).exists()


@pytest.mark.parametrize("command", [
    "katana -u https://target.test/account -H {headers}",
    "cd /tmp && timeout 30 katana -u https://target.test/account -H {headers} -o crawl.jsonl | tail -5",
    "cd /tmp && timeout 30 katana -u https://target.test/account -H {headers} -o crawl.jsonl",
    "cd /tmp && katana -u https://target.test/account --headers={headers} | tail -5",
    "runtime-crawler --url https://target.test/account --request @{request_json}",
])
def test_controller_captures_prepared_material_dispatch(context, command):
    from modules.operation_plugins.web.crawl_identity import prepared_invocation_context

    context[1].params.clear()
    prepared = prepare()
    proof = prepared_invocation_context("shell", {"command": command.format(**prepared["files"])})
    if "|" in command:
        assert proof["authentication"] == []
        return
    (identity,) = proof["authentication"]
    assert identity["credential_id"] == "credential-A"
    assert identity["task_uid"] == "task-A"
    assert identity["operation_id"] == "OP"
    assert "secret" not in json.dumps(proof)
    if "-o crawl.jsonl" in command:
        assert "-o /tmp/crawl.jsonl" in identity["input"]["command"]


@pytest.mark.parametrize("case", ["unused", "tampered", "outside", "expired", "no_url", "substitution"])
def test_controller_rejects_unproven_material_dispatch(context, case):
    from modules.operation_plugins.web.crawl_identity import prepared_invocation_context

    prepared = prepare()
    path = prepared["files"]["headers"]
    command = f"katana -u https://target.test/account -H {path}"
    if case == "unused":
        command = f"echo {path} && katana -u https://target.test/account"
    elif case == "tampered":
        Path(path).write_text("Cookie: other")
    elif case == "outside":
        command = command.replace("target.test", "outside.test")
    elif case == "expired":
        material.invalidate_mapping_material("credential-A")
    elif case == "no_url":
        command = f"katana -H {path}"
    elif case == "substitution":
        command = f"katana -u $(echo https://target.test/account) -H {path}"
    assert prepared_invocation_context("shell", {"command": command})["authentication"] == []


def test_native_crawl_identity_is_captured_before_material_cleanup(context):
    from strands.hooks.events import AfterToolCallEvent, BeforeToolCallEvent

    from modules.handlers.tool_recovery import ToolOutcomeJournal, ToolOutcomeRecordingHook

    prepared = prepare()
    invocation = {"toolUseId": "crawl", "name": "specialized_recon_orchestrator", "input": {
        "target": "https://target.test/account", "material_ref": prepared["material_ref"],
    }}
    journal = ToolOutcomeJournal()
    hook = ToolOutcomeRecordingHook(journal)
    hook._before_tool(BeforeToolCallEvent(agent=None, selected_tool=None, tool_use=invocation, invocation_state={}))
    material.invalidate_mapping_material("credential-A")
    hook._after_tool(AfterToolCallEvent(agent=None, selected_tool=None, tool_use=invocation, invocation_state={},
                                      result={"status": "success", "content": [{"text": "done"}]}))
    proof = journal.entries()[0].invocation_context
    assert proof["authentication"][0]["credential_id"] == "credential-A"
    assert not Path(prepared["files"]["headers"]).exists()
