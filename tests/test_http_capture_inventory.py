"""Observed traffic retains distinct request bodies, headers and identity provenance."""

import json

import pytest

from modules.tools.http_capture_inventory import http_capture_inventory
from modules.tools.recon_inventory_manifest import _infer_format


def test_har_preserves_distinct_bodies_and_authentication_bindings():
    entries = []
    for body in ("{}", '{"filename":"a.txt"}'):
        entries.append(
            {
                "request": {
                    "method": "POST",
                    "url": "https://target.test/api/file?q=1",
                    "headers": [
                        {"name": "Authorization", "value": "secret"},
                        {"name": "Accept", "value": "application/json"},
                    ],
                    "postData": {"text": body, "mimeType": "application/json"},
                },
                "response": {"status": 404},
                "discovery_context": {"credential_id": "A"},
            }
        )
    text = json.dumps({"log": {"entries": entries}})
    assert _infer_format(text) == "http_capture"
    result = http_capture_inventory(
        text, target="https://target.test", target_id="target-1", source_ref="artifact:traffic.har"
    )
    assert len(result["items"]) == 2
    for item in result["items"]:
        attrs = item["attributes"]
        assert attrs["request_usage"]["headers"][0]["value"]["state"] == "symbolic"
        assert attrs["interaction"]["operation_provenance"] == "observed"
        assert attrs["usage_evidence"][0]["response_status"] == 404
    assert "secret" not in json.dumps(result)


@pytest.mark.parametrize("value", [[], {"entries": 1}])
def test_invalid_capture_shape(value):
    with pytest.raises(ValueError):
        http_capture_inventory(
            json.dumps(value), target="https://target.test", target_id="target-1", source_ref="artifact:x"
        )


def test_missing_capture_values_and_structured_body():
    value = {
        "entries": [
            {},
            {
                "request": {
                    "method": "PUT",
                    "url": "https://target.test/api/file",
                    "postData": {"params": [{"name": "file", "fileName": "a.txt"}]},
                }
            },
        ]
    }
    result = http_capture_inventory(
        json.dumps(value), target="https://target.test", target_id="target-1", source_ref="artifact:x"
    )
    assert result["unassessed_gaps"][0]["reason"] == "incomplete_http_capture"
    assert result["items"][0]["attributes"]["request_usage"]["body"]["state"] == "structured"
    result = http_capture_inventory(
        json.dumps({"request": {"method": "GET", "url": "https://target.test/x"}}),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:x",
    )
    assert result["items"][0]["attributes"]["request_usage"]["body"]["state"] == "absent"


def test_tool_capture_is_a_reusable_observed_request_usage():
    capture = {
        "authentication_context": {"mode": "authenticated", "credential_id": "A"},
        "request": {
            "method": "POST",
            "url": "https://target.test/api/file",
            "headers": {"Content-Type": "application/json"},
            "body": "{}",
        },
        "response": {"status_code": 404, "body": "Not Found"},
    }
    assert _infer_format(json.dumps(capture)) == "http_capture"
    manifest = http_capture_inventory(
        json.dumps(capture),
        target="https://target.test",
        target_id="target-1",
        source_ref="artifact:artifacts/http_captures/a.json",
    )
    attrs = manifest["items"][0]["attributes"]
    assert attrs["request_usage"]["body"]["value"] == "{}"
    assert attrs["usage_evidence"][0]["response_status"] == 404
    assert attrs["usage_evidence"][0]["discovery_context"]["credential_id"] == "A"
