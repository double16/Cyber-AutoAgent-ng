"""Authenticated crawler command and boundary regression tests."""

from types import SimpleNamespace

import pytest

from modules.tools import authenticated_crawl as crawler


@pytest.mark.parametrize("options", [{"depth": 0}, {"unexpected": True}, {"seed": "https://other.test"}])
def test_invalid_options(options):
    with pytest.raises(ValueError):
        crawler.crawl({"url": "https://site.test", "headers": {}}, "https://site.test", options)


def test_private_headers_scope_and_output(monkeypatch, tmp_path):
    from pathlib import Path

    files = []

    def run(command, **kwargs):
        header = Path(command[command.index("-H") + 1])
        files.append(header)
        assert header.stat().st_mode & 0o777 == 0o600
        assert header.read_text() == "Cookie: session=test-secret"
        assert "test-secret" not in str(command)
        assert "-dr" in command and "-cs" in command
        return SimpleNamespace(stdout='{"request":{"endpoint":"https://site.test/profile"}}')

    monkeypatch.setattr(crawler.subprocess, "run", run)
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {"https": "http://proxy.test"})
    output = tmp_path / "crawl.jsonl"
    result = crawler.crawl({"url": "https://site.test", "headers": {"Cookie": "session=test-secret"}},
                           "https://site.test", {"output_file": str(output)})
    assert result["limits"]["max_items"] == 500
    assert output.read_text() == result["output"]
    assert not files[0].exists()


@pytest.mark.parametrize("material,url", [
    ({"target": "https://site.test", "url": "https://site.test"}, "https://other.test"),
    ({"url": "https://site.test?key=secret"}, "https://site.test"),
])
def test_rejects_unsupported_material(material, url):
    with pytest.raises(ValueError):
        crawler.crawl(material, url, {})


def test_crawl_journals_actual_execution(monkeypatch, tmp_path):
    from modules.agents.multi_agent_workflow import MultiAgentWorkflowController
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    monkeypatch.setattr(crawler.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout="{}"))
    journal = ToolOutcomeJournal()
    crawler.crawl({"url": "https://site.test", "headers": {"Cookie": "test-session"}},
                  "https://site.test", {}, journal=journal)
    outcome = journal.entries()[0]
    assert outcome.success
    assert "crawl" in MultiAgentWorkflowController._outcome_execution_capabilities(outcome)
    assert "test-session" not in outcome.input_summary


def test_adapter_reads_material(monkeypatch, tmp_path):
    import json

    material = tmp_path / "material.json"
    material.write_text(json.dumps({"url": "https://site.test", "headers": {}}))
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    monkeypatch.setattr(crawler.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout="{}"))
    assert crawler.run_adapter(str(material), "https://site.test", {})["seed"] == "https://site.test"


@pytest.mark.parametrize("failure", [FileNotFoundError, TimeoutError])
def test_failed_launch_does_not_journal_success(monkeypatch, failure):
    from modules.handlers.tool_recovery import ToolOutcomeJournal

    def fail(*args, **kwargs):
        raise failure()

    monkeypatch.setattr(crawler.subprocess, "run", fail)
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    journal = ToolOutcomeJournal()
    with pytest.raises(failure):
        crawler.crawl({"url": "https://site.test", "headers": {}}, "https://site.test", {}, journal=journal)
    assert not journal.entries()


def test_authenticated_orchestrator_bypasses_cache(monkeypatch, tmp_path):
    from modules.tools import mapping_material
    from modules.tools import specialized_recon_orchestrator as recon

    monkeypatch.setattr(mapping_material, "_resolve", lambda ref: SimpleNamespace(
        values={"url": "https://site.test", "target": "https://site.test", "headers": {}}, credential_id="identity-A", owner=("OP", "task-A")))
    monkeypatch.setattr(recon, "get_cached_result", lambda *args: pytest.fail("Authenticated cache reuse"))
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    monkeypatch.setattr(crawler.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout='{"request":{"endpoint":"https://site.test/profile"}}'))
    import json

    result = json.loads(recon.specialized_recon_orchestrator("https://site.test", material_ref="reference"))
    assert result["endpoints"] == ["https://site.test/profile"]
    assert result["meta"]["authentication"]["credential_id"] == "identity-A"
    assert result["meta"]["format"] == "recon_result_v1"
    with pytest.raises(ValueError, match="requires output_file"):
        recon.specialized_recon_orchestrator("https://site.test", material_ref="reference", inventory_manifest="out")


@pytest.mark.network
@pytest.mark.parametrize("tool_name", ["katana", "feroxbuster", "gospider"])
def test_live_crawler_discovers_protected_navigation_without_leaking_auth(monkeypatch, tmp_path, tool_name):
    import shutil
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    if not shutil.which(tool_name):
        pytest.skip(f"{tool_name} is not installed")
    visited = []
    external = []

    class External(BaseHTTPRequestHandler):
        def do_GET(self):
            external.append(self.headers.get("Cookie"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    sink = ThreadingHTTPServer(("127.0.0.1", 0), External)
    external_url = f"http://127.0.0.1:{sink.server_port}/outside"

    class Protected(BaseHTTPRequestHandler):
        def do_GET(self):
            visited.append((self.path, self.headers.get("Cookie")))
            if self.headers.get("Cookie") != "session=local-test":
                self.send_response(401)
                self.end_headers()
                return
            if self.path == "/redirect":
                self.send_response(302)
                self.send_header("Location", external_url)
                self.end_headers()
                return
            if self.path not in {"/", "/profile"}:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            if self.path == "/":
                self.wfile.write(f'<a href="/profile">Profile</a><a href="/redirect">Redirect</a>'
                                 f'<a href="{external_url}">External</a>'.encode())
            else:
                self.wfile.write(b"<html><body>Authenticated profile</body></html>")

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Protected)
    servers = [server, sink]
    threads = [threading.Thread(target=value.serve_forever, daemon=True) for value in servers]
    for thread in threads:
        thread.start()
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    url = f"http://127.0.0.1:{server.server_port}/"
    wordlist = tmp_path / "words"
    wordlist.write_text("profile\nredirect\n")
    options = {"duration": 5}
    if tool_name == "katana":
        options["max_items"] = 10
    elif tool_name == "feroxbuster":
        options["wordlist"] = str(wordlist)
    try:
        result = crawler.crawl({"url": url, "headers": {"Cookie": "session=local-test"}}, url,
                               options, tool_name=tool_name)
        assert "/profile" in result["output"]
        assert all(cookie == "session=local-test" for _, cookie in visited)
        assert any(path == "/profile" for path, _ in visited)
        assert not external
    finally:
        for value in servers:
            value.shutdown()
            value.server_close()
        for thread in threads:
            thread.join()


@pytest.mark.parametrize("module", ["web", "web_recon"])
def test_runtime_crawler_guidance(module):
    from pathlib import Path

    policy = (Path(__file__).parents[1] / "src/modules/operation_plugins" / module / "task_policy.md").read_text()
    assert "An unavailable authentication adapter does not establish" in policy
    assert "Shell commands run through shell" in policy
    assert "material_ref" in policy


def test_authenticated_orchestrator_keeps_raw_provenance(monkeypatch, tmp_path):
    import json

    from modules.tools import mapping_material
    from modules.tools import specialized_recon_orchestrator as recon

    monkeypatch.setattr(mapping_material, "_resolve", lambda ref: SimpleNamespace(
        values={"url": "https://site.test", "target": "https://site.test", "headers": {}}, credential_id="identity-A", owner=("OP", "task-A")))
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    monkeypatch.setattr(crawler.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout='not-json\n{"request":{"endpoint":"https://site.test/app.js?mode=view"}}'))
    output = tmp_path / "recon.json"
    result = json.loads(recon.specialized_recon_orchestrator(
        "https://site.test", material_ref="reference", output_file=str(output)))
    assert json.loads(output.read_text()) == result
    assert result["parameters"] == ["mode"]
    assert result["js_files"] == ["https://site.test/app.js?mode=view"]
    assert result["meta"]["crawl_output_file"] == f"{output}.katana.jsonl"
    assert "not-json" in (tmp_path / "recon.json.katana.jsonl").read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["katana", "feroxbuster", "gospider"])
@pytest.mark.parametrize("journaled", [False, True])
async def test_builtin_adapter_runs_with_controller_journal(monkeypatch, tmp_path, tool_name, journaled):
    from modules.handlers.tool_recovery import ToolOutcomeJournal
    from modules.tools import mapping_authentication as mapping

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mapping, "_ADAPTERS", {})
    monkeypatch.setattr(mapping, "_request_material", lambda *args: {
        "url": "https://site.test", "headers": {"Cookie": "session=adapter-test"}})
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    monkeypatch.setattr(crawler.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout="{}"))
    from modules.tools import authentication as auth

    monkeypatch.setattr(auth, "_active_record", lambda *a, **k: (SimpleNamespace(task_uid="task-A"), {}, "id"))
    monkeypatch.setattr(auth, "_operation_id", lambda: "OP")
    journal = ToolOutcomeJournal()
    context = SimpleNamespace(agent=SimpleNamespace(callback_handler=SimpleNamespace(tool_outcome_journal=journal)))
    from contextlib import nullcontext

    from modules.tools import crawl_proxy

    monkeypatch.setattr(crawl_proxy, "origin_proxy", lambda *args: nullcontext("http://localhost:1234"))
    wordlist = tmp_path / "words"
    wordlist.write_text("profile")
    options = {"wordlist": str(wordlist)} if tool_name == "feroxbuster" else {}
    result = await mapping.authenticated_mapping_tool(tool_name, "https://site.test", "identity-A",
                                                     inputs=options, tool_context=context if journaled else None)
    assert result["status"] == "completed"
    assert result["credential_id"] == "identity-A"
    assert len(journal.entries()) == int(journaled)
    if journaled:
        from modules.agents.multi_agent_workflow import MultiAgentWorkflowController

        assert "crawl" in MultiAgentWorkflowController._outcome_execution_capabilities(journal.entries()[0])


def test_tool_runtime_schemas_hide_controller_context():
    from modules.tools.mapping_authentication import authenticated_mapping_tool
    from modules.tools.specialized_recon_orchestrator import specialized_recon_orchestrator

    mapping = authenticated_mapping_tool.tool_spec["inputSchema"]["json"]["properties"]
    recon = specialized_recon_orchestrator.tool_spec["inputSchema"]["json"]["properties"]
    assert "tool_context" not in mapping and "tool_context" not in recon
    assert "material_ref" in recon
    description = authenticated_mapping_tool.tool_spec["description"]
    assert all(name in description for name in crawler.BUILTIN_CRAWLERS)
    assert "origin-wide" in description and "wordlist" in description


def test_authenticated_manifest_uses_raw_crawl_and_resolved_target(monkeypatch, tmp_path):
    import json

    from modules.tools import mapping_material
    from modules.tools import recon_inventory_manifest as manifest
    from modules.tools import specialized_recon_orchestrator as recon

    monkeypatch.setattr(mapping_material, "_resolve", lambda ref: SimpleNamespace(
        values={"url": "https://site.test", "target": "https://site.test", "headers": {}}, credential_id="identity-A", owner=("OP", "task-A")))
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    monkeypatch.setattr(crawler.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout='{}\n[]\n{"request":{"endpoint":"https://site.test/profile"}}'))
    monkeypatch.setattr(manifest, "resolve_inventory_target", lambda value: (value, "target-2"))
    calls = []
    monkeypatch.setattr(manifest, "recon_output_to_inventory_manifest", lambda **kwargs: (calls.append(kwargs) or {"artifact_ref": "artifact:artifacts/inventory.json"}))
    output = tmp_path / "result.json"
    result = json.loads(recon.specialized_recon_orchestrator("https://site.test", material_ref="reference",
                                        output_file=str(output), inventory_manifest=str(tmp_path / "inventory.json")))
    assert result["inventory_manifest"]["artifact_ref"] == "artifact:artifacts/inventory.json"
    assert calls[0]["source_artifact"] == f"{output}.katana.jsonl"
    assert calls[0]["target_id"] == "target-2"


@pytest.mark.parametrize("tool_name", ["feroxbuster", "gospider"])
def test_additional_crawlers_private_requests(monkeypatch, tmp_path, tool_name):
    from contextlib import nullcontext
    from pathlib import Path

    from modules.tools import crawl_proxy

    monkeypatch.setattr(crawl_proxy, "origin_proxy", lambda *args: nullcontext("http://localhost:1234"))
    wordlist = tmp_path / "words"
    wordlist.write_text("profile\nsettings\n")
    files = []

    def run(command, **kwargs):
        flag = "--request-file" if tool_name == "feroxbuster" else "--burp"
        path = Path(command[command.index(flag) + 1])
        files.append(path)
        assert path.stat().st_mode & 0o777 == 0o600
        assert "Cookie: session=private" in path.read_text()
        assert "GET / HTTP/1.1" in path.read_text()
        assert "session=private" not in str(command)
        assert "--proxy" in command
        assert kwargs["check"] is True
        assert kwargs["timeout"] == 135
        if tool_name == "gospider":
            assert "--no-redirect" in command
            assert "--whitelist" in command
        return SimpleNamespace(stdout="https://site.test/profile")

    monkeypatch.setattr(crawler.subprocess, "run", run)
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    options = {"wordlist": str(wordlist)} if tool_name == "feroxbuster" else {}
    result = crawler.crawl({"url": "https://site.test", "headers": {"Cookie": "session=private"}},
                           "https://site.test", options, tool_name=tool_name)
    assert result["format"] == ("feroxbuster" if tool_name == "feroxbuster" else "gospider_text")
    assert "max_items" not in result["limits"]
    assert not files[0].exists()


@pytest.mark.parametrize("tool_name,material,options", [
    ("other", {}, {}),
    ("gospider", {"target": "https://site.test/app"}, {}),
    ("gospider", {}, {"max_items": 10}),
    ("feroxbuster", {}, {}),
    ("feroxbuster", {}, {"wordlist": "missing-file"}),
])
def test_additional_crawlers_fail_closed(monkeypatch, tool_name, material, options):
    monkeypatch.setattr(crawler.subprocess, "run", lambda *a, **k: pytest.fail("Must not launch"))
    with pytest.raises(ValueError):
        crawler.crawl({"url": "https://site.test/app", "headers": {}, **material},
                      "https://site.test/app", options, tool_name=tool_name)


@pytest.mark.asyncio
@pytest.mark.parametrize("tool_name", ["feroxbuster", "gospider"])
async def test_additional_adapter_invalid_input_is_coverage_gap(monkeypatch, tool_name):
    from modules.tools import mapping_authentication as mapping

    monkeypatch.setattr(mapping, "_ADAPTERS", {})
    monkeypatch.setattr(mapping, "_request_material", lambda *args: {
        "url": "https://site.test", "headers": {"Cookie": "session=private"}})
    monkeypatch.setattr(crawler.subprocess, "run", lambda *a, **k: pytest.fail("Must not launch"))
    result = await mapping.authenticated_mapping_tool(tool_name, "https://site.test", "identity-A",
                                                     inputs={"max_items": 5})
    assert result["status"] == "coverage_gap"
    assert result["error_type"] == "ValueError"
