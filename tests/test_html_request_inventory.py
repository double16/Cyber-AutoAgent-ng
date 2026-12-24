"""Native HTML usages retain form inputs, body encoding and link query strings."""

import json

import pytest

from modules.tools.html_request_inventory import html_inventory


def test_links_and_get_post_forms_are_separate_usages():
    result = html_inventory(
        """<a href="/api/file?path=a&type=text/plain">Read</a>
<a href="#part">Skip</a><a href="https://outside.test/x">External</a>
<form action="/api/search"><input name="q" required><input disabled name="skip">
<input type="submit" name="submit"><input name="empty" value=""></form>
<form action="/api/upload" method="post" enctype="multipart/form-data"><input type="file" name="file"></form>
<form onsubmit="send()"><input name="x"></form><form method="dialog"></form>""",
        page_url="https://target.test/page",
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:a.html",
    )
    usages = [item["attributes"]["request_usage"] for item in result["items"]]
    assert len(usages) == 3
    assert usages[0]["parameters"][0]["value"]["value"] == "a"
    assert [p["name"] for p in usages[1]["parameters"]] == ["q", "empty"]
    assert usages[1]["parameters"][0]["required"] is True
    assert usages[2]["body"]["encoding"] == "multipart/form-data"
    assert usages[2]["body"]["fields"][0]["location"] == "body"
    assert usages[2]["body"]["fields"][0]["part_type"] == "file"
    assert "filename" not in usages[2]["body"]["fields"][0]
    assert {gap["reason"] for gap in result["unassessed_gaps"]} == {
        "script_controlled_form",
        "unsupported_form_method",
        "out_of_scope_usage",
    }


def test_sensitive_form_and_link_values_are_masked():
    result = html_inventory(
        '<a href="/search?access_token=link-secret&q=kept">Search</a>'
        '<form action="/login" method="post">'
        '<input type="password" name="pw" value="password-secret">'
        '<input name="client_secret" value="field-secret">'
        '<input name="user" value="bob"></form>',
        page_url="https://target.test/page",
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:a.html",
    )
    serialized = json.dumps(result)
    assert "link-secret" not in serialized and "password-secret" not in serialized
    assert "field-secret" not in serialized and '"kept"' in serialized and '"bob"' in serialized
    link_usage = result["items"][0]["attributes"]["request_usage"]
    assert link_usage["parameters"][0]["value"] == {"state": "symbolic", "expression": "masked_sensitive"}
    form_usage = result["items"][1]["attributes"]["request_usage"]
    assert form_usage["body"]["fields"][0]["value"] == {"state": "symbolic", "expression": "masked_sensitive"}
    assert form_usage["body"]["fields"][1]["value"] == {"state": "symbolic", "expression": "masked_sensitive"}


def test_post_form_action_query_parameters_are_masked():
    result = html_inventory(
        '<form action="/login?access_token=LEAK1&user=bob&sessionid=LEAK1B" method="post">'
        '<input name="note" value="x"></form>',
        page_url="https://target.test/page",
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:a.html",
    )
    serialized = json.dumps(result)
    assert "LEAK1" not in serialized and "LEAK1B" not in serialized
    assert '"bob"' in serialized and '"x"' in serialized
    usage = result["items"][0]["attributes"]["request_usage"]
    assert usage["method"] == "POST"
    assert usage["url"] == "https://target.test/login"
    assert usage["parameters"][0] == {
        "name": "access_token",
        "location": "query",
        "value": {"state": "symbolic", "expression": "masked_sensitive"},
    }
    assert usage["parameters"][1]["value"] == {"state": "literal", "value": "bob"}
    assert usage["parameters"][2]["value"] == {"state": "symbolic", "expression": "masked_sensitive"}


def test_get_form_uses_inputs_not_action_query():
    # GET forms build parameters from inputs, so an action query is not
    # retained as request parameters and cannot leak through that path.
    result = html_inventory(
        '<form action="/search?password=LEAKG&position=home" method="get">'
        '<input name="q" value="kept"></form>',
        page_url="https://target.test/page",
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:a.html",
    )
    serialized = json.dumps(result)
    assert "LEAKG" not in serialized
    assert '"kept"' in serialized
    usage = result["items"][0]["attributes"]["request_usage"]
    assert usage["method"] == "GET"
    assert usage["url"] == "https://target.test/search"
    assert [parameter["name"] for parameter in usage["parameters"]] == ["q"]
    assert usage["parameters"][0]["value"] == {"state": "literal", "value": "kept"}


def test_script_controlled_form_gap_keeps_only_action_path():
    result = html_inventory(
        '<form onsubmit="send()" action="/login?access_token=LEAK3&user=bob"><input name="x"></form>'
        '<form onsubmit="send()" action="https://target.test/other?pin=LEAK4"><input name="y"></form>',
        page_url="https://target.test/page",
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:a.html",
    )
    serialized = json.dumps(result)
    assert "LEAK3" not in serialized and "LEAK4" not in serialized
    gaps = [gap for gap in result["unassessed_gaps"] if gap["reason"] == "script_controlled_form"]
    assert gaps == [
        {"reason": "script_controlled_form", "action": "/login"},
        {"reason": "script_controlled_form", "action": "/other"},
    ]


def test_bound_discovery_context_is_stamped():
    bound = {"mode": "authenticated", "credential_ids": ["cred-1"], "subject_ref": "https://target.test/page"}
    result = html_inventory(
        '<a href="/private">Private</a>',
        page_url="https://target.test/page",
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:a.html",
        discovery_context=bound,
        subject_ref=bound["subject_ref"],
    )
    evidence = result["items"][0]["attributes"]["usage_evidence"][0]
    assert evidence["discovery_context"] == bound
    assert evidence["subject_ref"] == bound["subject_ref"]
    assert "unknown" not in json.dumps(result)


def test_empty_html_reports_no_items_and_read_source_identifies_it(monkeypatch, tmp_path):
    result = html_inventory(
        "<html><body>no controls</body></html>",
        page_url="https://target.test/page",
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:a.html",
    )
    assert result["items"] == []
    from modules.tools import recon_inventory_manifest as recon

    monkeypatch.setattr("modules.tools.artifact._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr("modules.tools.memory._operation_output_root", lambda: str(tmp_path))
    monkeypatch.setattr(recon, "resolve_inventory_target", lambda *_: ("https://target.test", "target-1"))
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "empty.html").write_text("<html><body>no controls</body></html>", encoding="utf-8")
    with pytest.raises(
        ValueError, match=r"html source produced no in-scope inventory items: artifact:artifacts/empty\.html"
    ):
        recon._read_inventory_source("artifact:artifacts/empty.html", source_format="html")
