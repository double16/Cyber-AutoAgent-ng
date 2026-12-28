"""Producer-recorded artifact lineage in controller tool outcomes."""

import hashlib
import json

import pytest

from modules.handlers.tool_recovery import ToolOutcomeJournal
from modules.tools import artifact_lineage as lineage_module
from modules.tools.artifact_lineage import (
    BUNDLE_ANALYSIS,
    INVENTORY_CONVERSION,
    ArtifactLineageLink,
    extract_artifact_lineage,
    make_lineage_link,
    parse_artifact_lineage,
)


def _journal(**kwargs):
    defaults = {"tool_use_id": "t1", "tool_name": "probe", "success": True, "correctable": False,
                "tool_input": {}, "output": ""}
    defaults.update(kwargs)
    return ToolOutcomeJournal().append(**defaults)


def test_journal_records_structured_lineage_with_producer_role():
    digest = "a" * 64
    outcome = _journal(
        tool_name="client_bundle_inventory",
        tool_input={"source_artifact": "artifact:artifacts/app.js"},
        output=json.dumps({
            "extraction_artifact": "artifact:artifacts/extraction.json",
            "artifact_lineage": [{
                "input_ref": "artifact:artifacts/app.js",
                "output_ref": "artifact:artifacts/extraction.json",
                "producer_role": BUNDLE_ANALYSIS,
                "input_digest": digest,
                "output_digest": "b" * 64,
            }],
        }),
    )

    assert outcome.artifact_lineage == (
        ArtifactLineageLink(
            output_ref="artifact:artifacts/extraction.json",
            producer_role=BUNDLE_ANALYSIS,
            input_ref="artifact:artifacts/app.js",
            input_digest=digest,
            output_digest="b" * 64,
        ),
    )
    assert outcome.input_artifact_refs == ("artifact:artifacts/app.js",)


def test_journal_records_explicit_lineage_and_drops_failed_outcomes():
    link = make_lineage_link(
        output_ref="artifact:artifacts/crawl.jsonl",
        producer_role="authenticated_acquisition",
        subject="https://site.test",
    )
    assert link is not None
    outcome = _journal(tool_name="shell", tool_input={"url": "https://site.test"},
                       output={"artifact_ref": "artifact:artifacts/crawl.jsonl"}, artifact_lineage=[link])
    assert outcome.artifact_lineage == (link,)

    failed = _journal(tool_use_id="t2", success=False, output={"artifact_lineage": [{
        "input_ref": "artifact:artifacts/app.js", "output_ref": "artifact:artifacts/out.json",
        "producer_role": BUNDLE_ANALYSIS}]})
    assert failed.artifact_lineage == ()


def test_shared_filename_and_matching_url_do_not_establish_lineage():
    # The output mentions the same filename and the same URL as the input, but
    # no producer recorded a structured link.
    outcome = _journal(
        tool_name="recon_output_to_inventory_manifest",
        tool_input={"source_artifact": "artifact:artifacts/app.js", "url": "https://target.test/app.js"},
        output="Converted https://target.test/app.js to artifact:artifacts/app.js inventory",
    )
    assert outcome.input_artifact_refs
    assert outcome.artifact_lineage == ()


def test_marker_lineage_is_extracted_but_stripped_from_visible_output():
    marker = lineage_module.artifact_lineage_marker([ArtifactLineageLink(
        output_ref="artifact:artifacts/page.html", producer_role="browser_capture",
        subject="https://target.test")])
    outcome = _journal(tool_name="browser_get_page_html",
                       output=f"HTML content saved to artifact: /tmp/page.html\n{marker}")
    assert outcome.artifact_lineage[0].producer_role == "browser_capture"
    assert outcome.output_summary == "HTML content saved to artifact: /tmp/page.html"


def test_malformed_lineage_entries_are_dropped_not_trusted():
    outcome = _journal(output=json.dumps({
        "artifact_lineage": [
            {"input_ref": "artifact:a", "output_ref": "artifact:b", "producer_role": "unknown_role"},
            {"input_ref": "artifact:a", "output_ref": "artifact:a", "producer_role": BUNDLE_ANALYSIS},
            {"input_ref": "artifact:a", "output_ref": "artifact:c", "producer_role": INVENTORY_CONVERSION,
             "output_digest": "not-hex"},
            "garbage",
        ]
    }))
    assert [link.output_ref for link in outcome.artifact_lineage] == ["artifact:c"]
    assert outcome.artifact_lineage[0].output_digest is None


def test_parse_rejects_non_structured_values():
    assert parse_artifact_lineage("artifact:artifacts/app.js") == ()
    assert extract_artifact_lineage({"artifact_ref": "artifact:artifacts/out.json"}) == ()
    assert extract_artifact_lineage("see https://target.test/app.js") == ()
    assert make_lineage_link(output_ref="", producer_role=BUNDLE_ANALYSIS) is None
    assert make_lineage_link(output_ref="artifact:x", producer_role="nope") is None


def test_positive_chain_across_producers_is_presumable_from_outcomes():
    bundle = _journal(tool_use_id="bundle", tool_name="client_bundle_inventory",
                      tool_input={"source_artifact": "artifact:artifacts/app.js"},
                      output=json.dumps({"artifact_lineage": [{
                          "input_ref": "artifact:artifacts/app.js",
                          "output_ref": "artifact:artifacts/extraction.json",
                          "producer_role": BUNDLE_ANALYSIS}]}))
    converted = _journal(tool_use_id="convert", tool_name="recon_output_to_inventory_manifest",
                         tool_input={"source_artifact": "artifact:artifacts/extraction.json"},
                         output=json.dumps({"artifact_lineage": [{
                             "input_ref": "artifact:artifacts/extraction.json",
                             "output_ref": "artifact:artifacts/inventory.json",
                             "producer_role": INVENTORY_CONVERSION}]}))
    chain = {link.input_ref: link for outcome in (bundle, converted) for link in outcome.artifact_lineage}
    assert chain["artifact:artifacts/extraction.json"].output_ref == "artifact:artifacts/inventory.json"


def test_browser_capture_marker_requires_a_real_file(tmp_path):
    from modules.tools.browser import _browser_capture_marker, _har_lineage_marker

    assert _browser_capture_marker(str(tmp_path / "missing.html")) == ""
    capture = tmp_path / "page.html"
    capture.write_text("<html></html>", encoding="utf-8")
    marker = _browser_capture_marker(str(capture), "https://target.test")
    assert extract_artifact_lineage(marker)[0].output_ref == f"artifact:{capture}"
    assert extract_artifact_lineage(marker)[0].producer_role == "browser_capture"
    assert _har_lineage_marker(f"[Full HAR saved to {capture}]")
    assert _har_lineage_marker("no capture here") == ""


def test_authenticated_crawl_journals_acquisition_lineage(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from modules.tools import authenticated_crawl as crawler

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(crawler, "resolve_request_proxies", lambda *args, **kwargs: {})
    monkeypatch.setattr(crawler.subprocess, "run",
                        lambda *args, **kwargs: SimpleNamespace(stdout='{"request":{"endpoint":"https://site.test/p"}}'))
    journal = ToolOutcomeJournal()
    crawler.crawl({"url": "https://site.test", "headers": {"Cookie": "s=test"}}, "https://site.test", {}, journal=journal)
    (link,) = journal.entries()[0].artifact_lineage
    assert link.producer_role == "authenticated_acquisition"
    assert link.subject == "https://site.test"
    assert link.output_digest == hashlib.sha256(b'{"request":{"endpoint":"https://site.test/p"}}').hexdigest()
    assert link.input_ref == ""


def test_client_bundle_inventory_returns_bundle_and_conversion_lineage(monkeypatch, tmp_path):
    from modules.tools import client_bundle_inventory as bundle_tool

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "app.js").write_text('const api = "/api/products";', encoding="utf-8")
    monkeypatch.setattr("modules.tools.artifact._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(bundle_tool, "resolve_inventory_target", lambda *_: ("https://target.test", "target-1"))
    monkeypatch.setattr(bundle_tool, "_format_bundle_with_webcrack", lambda _path: (None, "unavailable"))

    result = json.loads(bundle_tool.client_bundle_inventory(
        "artifact:artifacts/app.js", "artifacts/extraction.json", "artifacts/inventory.json"))

    by_role = {(link["producer_role"], link["input_ref"], link["output_ref"]) for link in result["artifact_lineage"]}
    assert ("bundle_analysis", "artifact:artifacts/app.js", "artifact:artifacts/extraction.json") in by_role
    assert ("inventory_conversion", "artifact:artifacts/extraction.json",
            result["inventory_manifest"]["artifact_ref"]) in by_role
    assert result["inventory_manifest"]["sha256"] == next(
        link["output_digest"] for link in result["artifact_lineage"]
        if link["producer_role"] == "inventory_conversion")
    journal = ToolOutcomeJournal().append(
        tool_use_id="bundle", tool_name="client_bundle_inventory", success=True, correctable=False,
        tool_input={"source_artifact": "artifact:artifacts/app.js"}, output=json.dumps(result))
    assert len(journal.artifact_lineage) == 2


def test_recon_conversion_returns_lineage(monkeypatch, tmp_path):
    from modules.tools import recon_inventory_manifest as converter

    monkeypatch.setattr("modules.tools.artifact._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(converter, "resolve_inventory_target", lambda *_: ("https://target.test", "target-1"))
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    source = artifacts / "katana.txt"
    source.write_text("https://target.test/login\nhttps://target.test/profile\n", encoding="utf-8")

    result = json.loads(converter.recon_output_to_inventory_manifest(
        source_artifact="artifact:artifacts/katana.txt", output_file="artifacts/inventory.json"))

    assert result["artifact_lineage"] == [{
        "input_ref": "artifact:artifacts/katana.txt",
        "output_ref": result["artifact_ref"],
        "producer_role": "inventory_conversion",
        "subject": "",
        "input_digest": hashlib.sha256(source.read_bytes()).hexdigest(),
        "output_digest": result["sha256"],
    }]


@pytest.mark.asyncio
async def test_mapping_fetch_artifact_returns_acquisition_lineage(monkeypatch):
    from modules.tools import api_manifest_discovery as discovery

    monkeypatch.setattr(discovery, "resolve_inventory_target", lambda *_: ("https://target.test", "target-1"))
    monkeypatch.setattr(discovery, "mapping_auth_context", lambda _id: {"mode": "anonymous", "credential_id": ""})
    monkeypatch.setattr("modules.tools.client_bundle_inventory._write_binary_artifact",
                        lambda path, content: "artifact:" + path)
    monkeypatch.setattr(discovery, "_write_json_artifact", lambda path, value: "artifact:" + path)

    async def fetch(*args):
        return {"status": 200, "body": "fetch('/api/x')"}

    monkeypatch.setattr(discovery, "http_request", fetch)
    result = json.loads(await discovery.mapping_fetch_artifact("https://target.test/app.js", "artifacts/app.js"))

    roles = {link["producer_role"] for link in result["artifact_lineage"]}
    assert roles == {"api_acquisition"}
    assert result["artifact_lineage"][0]["output_ref"] == "artifact:artifacts/app.js"
    assert result["artifact_lineage"][0]["subject"] == "https://target.test/app.js"
    assert result["artifact_lineage"][0]["output_digest"] == hashlib.sha256(b"fetch('/api/x')").hexdigest()
