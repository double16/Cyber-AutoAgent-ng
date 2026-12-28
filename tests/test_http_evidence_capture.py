"""Per-request evidence survives identical responses and concurrent identity comparisons."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from modules.tools.http_evidence_capture import capture_http_exchange


def test_identical_responses_have_independent_identity_and_request_evidence(tmp_path):
    def capture(identity):
        return capture_http_exchange(
            str(tmp_path),
            task_uid="task",
            credential_id=identity,
            method="POST",
            url="https://target.test/api/file",
            headers={"Content-Type": "application/json"},
            body="{}",
            response={"status_code": 404, "body": "Not Found"},
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        refs = list(pool.map(capture, ("A", "B")))
    assert len(set(refs)) == 2
    payloads = [json.loads((tmp_path / ref.removeprefix("artifact:")).read_text()) for ref in refs]
    assert {p["authentication_context"]["credential_id"] for p in payloads} == {"A", "B"}
    assert all(p["request"]["body"] == "{}" for p in payloads)
    assert payloads[0]["request_fingerprint"] == payloads[1]["request_fingerprint"]
    assert not list((tmp_path / "artifacts/http_captures").glob(".capture-*"))


def test_capture_failure_removes_staging_file(tmp_path, monkeypatch):
    def fail(*args):
        raise OSError("disk failure")

    monkeypatch.setattr("modules.tools.http_evidence_capture.os.replace", fail)
    with pytest.raises(OSError):
        capture_http_exchange(
            str(tmp_path),
            task_uid="task",
            credential_id="A",
            method="GET",
            url="https://target.test/x",
            headers={},
            body=None,
            response={},
        )
    assert list((Path(tmp_path) / "artifacts/http_captures").iterdir()) == []


@pytest.mark.parametrize("mode,credential", [("invalid", ""), ("anonymous", "id"), ("authenticated", "")])
def test_capture_rejects_inconsistent_identity(tmp_path, mode, credential):
    with pytest.raises(ValueError):
        capture_http_exchange(
            str(tmp_path), task_uid="task", credential_id=credential, method="GET",
            url="https://target.test", headers={}, body=None, response={}, authentication_mode=mode,
        )
    assert not (tmp_path / "artifacts").exists()


@pytest.mark.parametrize("url,headers,expected", [
    ("https://target.test/path?q=value", {"Accept": "application/json"}, "anonymous"),
    ("https://target.test/path?api_key=value", {}, "unknown"),
    ("https://user:pass@target.test", {}, "unknown"),
    ("https://target.test", {"Cookie": "value"}, "unknown"),
    ("https://target.test", {"X-Api-Key": "value"}, "unknown"),
])
def test_raw_request_identity_is_conservative(url, headers, expected):
    from modules.tools.http_evidence_capture import raw_request_authentication_mode

    assert raw_request_authentication_mode(url, headers) == expected
