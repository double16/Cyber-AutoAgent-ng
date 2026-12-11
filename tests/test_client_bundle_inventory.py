import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from modules.handlers.utils import get_tool_spec
from modules.tools import client_bundle_inventory as bundle_tool
from modules.tools.client_auth_extraction import extract_storage_header_bindings


def _operation_root(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        "modules.tools.artifact._operation_output_root", lambda: str(tmp_path)
    )
    monkeypatch.setattr(
        "modules.tools.memory._operation_output_root", lambda: str(tmp_path)
    )


def test_bundle_extraction_separates_patterns_and_templates_from_concrete_routes():
    extracted = bundle_tool._bundle_inventory(
        '\"/userlogin\";\"/usersignup\";\"/*\";\"/${user}/login\";\"/:id/signup\";\"/$\";\"/>\";',
        "https://target.test",
    )
    assert extracted["spa_routes"] == ["/userlogin", "/usersignup"]
    assert extracted["route_candidates"] == [
        {"value": "/*", "classification": "pattern"},
        {"value": "/${user}/login", "classification": "template"},
        {"value": "/:id/signup", "classification": "template"},
    ]


def test_client_bundle_inventory_exposes_required_runtime_schema():
    schema = get_tool_spec(bundle_tool.client_bundle_inventory)["inputSchema"]["json"]

    assert schema["required"] == [
        "source_artifact",
        "output_file",
        "inventory_manifest",
    ]
    assert set(schema["properties"]) == {
        "source_artifact",
        "output_file",
        "inventory_manifest",
        "target",
        "target_id",
    }


def test_storage_header_extractor_handles_object_headers_methods_and_axios():
    bindings = extract_storage_header_bindings(
        '''
        fetch(url, {headers: {Authorization: "Bearer " + localStorage.getItem("token")}});
        headers.append("X-Session", sessionStorage.getItem("session_id"));
        axios.defaults.headers.common.XApiKey = localStorage.getItem("api_key");
        localStorage.setItem("unused", "value");
        headers.set("X-Dynamic", makeHeader(localStorage.getItem("token")));
        '''
    )

    assert bindings == [
        {"header_name": "Authorization", "storage_key": "token", "value_template": "Bearer {value}"},
        {"header_name": "X-Session", "storage_key": "session_id", "value_template": "{value}"},
        {"header_name": "XApiKey", "storage_key": "api_key", "value_template": "{value}"},
    ]


def test_client_bundle_inventory_writes_extraction_and_scoped_manifest(
    monkeypatch, tmp_path: Path
):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    bundle = artifacts / "app.js"
    bundle.write_text(
        """
        const products = \"/api/products\";
        const profile = \"/userprofile\";
        const asset = \"/assets/app.js\";
        sessionStorage.setItem(\"token\", value);
        fetch(url, { headers: { authorization: sessionStorage.getItem(\"token\") }, credentials: \"include\" });
        //# sourceMappingURL=app.js.map
        const remote = \"https://example.invalid/api/ignored\";
        """,
        encoding="utf-8",
    )
    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(
        bundle_tool,
        "resolve_inventory_target",
        lambda *_args: ("http://target.test:3000", "target-1"),
    )

    result = json.loads(
        bundle_tool.client_bundle_inventory(
            "artifact:artifacts/app.js",
            "artifacts/bundle-inventory.json",
            "artifacts/inventory-manifest.json",
        )
    )

    extraction = json.loads(
        (artifacts / "bundle-inventory.json").read_text(encoding="utf-8")
    )
    manifest = json.loads(
        (artifacts / "inventory-manifest.json").read_text(encoding="utf-8")
    )
    assert result["api_path_count"] == 1
    assert extraction["extraction_summary"] == {
        name: result[name] for name in (
            "request_operation_count", "unresolved_request_count", "request_analysis_status",
            "spa_route_count", "api_path_count",
        )
    }
    assert extraction["api_paths"] == ["/api/products"]
    assert extraction["spa_routes"] == ["/userprofile"]
    assert extraction["auth_storage_keys"] == ["token"]
    assert extraction["auth_storage_header_bindings"] == [{
        "header_name": "authorization", "storage_key": "token", "value_template": "{value}"
    }]
    assert extraction["source_map_references"] == ["app.js.map"]
    assert extraction["external_origins"] == ["https://example.invalid"]
    assert all("example.invalid" not in item["value"] for item in manifest["items"])
    assert not any(
        item["value"] == "http://target.test:3000/api/products"
        for item in manifest["items"]
    )


def test_client_bundle_inventory_writes_target_service_for_empty_bundle(
    monkeypatch, tmp_path: Path
):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "empty.js").write_text("minified", encoding="utf-8")
    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(
        bundle_tool,
        "resolve_inventory_target",
        lambda *_args: ("https://target.test", "target-1"),
    )

    bundle_tool.client_bundle_inventory(
        "artifact:artifacts/empty.js",
        "artifacts/empty-extraction.json",
        "artifacts/empty-manifest.json",
    )

    manifest = json.loads(
        (artifacts / "empty-manifest.json").read_text(encoding="utf-8")
    )
    assert [item["kind"] for item in manifest["items"]] == ["service", "endpoint"]


def test_client_bundle_inventory_preserves_spa_registration_and_authentication_workflows(
    monkeypatch, tmp_path: Path
):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "app.js").write_text(
        'const routes = ["/usersignup", "/userlogin", "/newuserlogin"];',
        encoding="utf-8",
    )
    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(
        bundle_tool,
        "resolve_inventory_target",
        lambda *_args: ("https://target.test", "target-1"),
    )

    result = json.loads(
        bundle_tool.client_bundle_inventory(
            "artifact:artifacts/app.js",
            "artifacts/bundle-inventory.json",
            "artifacts/inventory-manifest.json",
        )
    )
    manifest = json.loads((artifacts / "inventory-manifest.json").read_text(encoding="utf-8"))
    workflows = {item["value"]: item["attributes"] for item in manifest["items"] if item["kind"] == "workflow"}

    assert result["registration_route_count"] == 1
    assert set(workflows) == {
        "Self-registration route: https://target.test/usersignup",
        "Authentication route: https://target.test/userlogin",
        "Authentication route: https://target.test/newuserlogin",
    }
    assert workflows["Self-registration route: https://target.test/usersignup"]["registration"] == {
        "enabled": True,
        "target": "https://target.test",
        "url": "https://target.test/usersignup",
        "roles": ["user"],
        "evidence_refs": ["artifact:artifacts/bundle-inventory.json"],
    }
    assert "registration" not in workflows["Authentication route: https://target.test/userlogin"]


def test_client_bundle_inventory_persists_webcrack_derivative_without_raw_reference(
    monkeypatch, tmp_path: Path
):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "app.js").write_text('const api="/api/raw";', encoding="utf-8")
    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(
        bundle_tool,
        "resolve_inventory_target",
        lambda *_args: ("https://target.test", "target-1"),
    )
    monkeypatch.setattr(bundle_tool.shutil, "which", lambda _command: "/usr/bin/webcrack")

    def write_formatted_bundle(command, **_kwargs):
        output_directory = Path(command[command.index("--output") + 1])
        assert not output_directory.exists()
        output_directory.mkdir()
        (output_directory / "deobfuscated.js").write_text(
            'const api = "/api/formatted";\n', encoding="utf-8"
        )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(bundle_tool.subprocess, "run", write_formatted_bundle)

    result = json.loads(
        bundle_tool.client_bundle_inventory(
            "artifact:artifacts/app.js",
            "artifacts/bundle-inventory.json",
            "artifacts/inventory-manifest.json",
        )
    )
    extraction = json.loads(
        (artifacts / "bundle-inventory.json").read_text(encoding="utf-8")
    )

    assert result["format_status"] == "formatted"
    assert result["formatted_artifact"] == "artifact:artifacts/app.webcrack.js"
    assert (artifacts / "app.webcrack.js").is_file()
    assert extraction["analysis_artifact"] == "artifact:artifacts/app.webcrack.js"
    manifest = json.loads((artifacts / "inventory-manifest.json").read_text())
    assert all(item["attributes"]["implementation_refs"] == [extraction["analysis_artifact"]]
               for item in manifest["items"])
    assert extraction["api_paths"] == ["/api/formatted"]
    assert "artifact:artifacts/app.js" not in json.dumps(extraction)


def test_client_bundle_inventory_exposes_raw_bundle_when_webcrack_is_unavailable(
    monkeypatch, tmp_path: Path
):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "app.js").write_text('const api="/api/raw";', encoding="utf-8")
    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(
        bundle_tool,
        "resolve_inventory_target",
        lambda *_args: ("https://target.test", "target-1"),
    )
    monkeypatch.setattr(bundle_tool.shutil, "which", lambda _command: None)

    result = json.loads(
        bundle_tool.client_bundle_inventory(
            "artifact:artifacts/app.js",
            "artifacts/bundle-inventory.json",
            "artifacts/inventory-manifest.json",
        )
    )
    extraction = json.loads(
        (artifacts / "bundle-inventory.json").read_text(encoding="utf-8")
    )

    assert result["format_status"] == "unavailable"
    assert result["formatted_artifact"] is None
    assert extraction["analysis_artifact"] == "artifact:artifacts/app.js"


def test_client_bundle_inventory_rejects_output_outside_operation(
    monkeypatch, tmp_path: Path
):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "app.js").write_text("const api = '/api/products';", encoding="utf-8")
    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(
        bundle_tool,
        "resolve_inventory_target",
        lambda *_args: ("https://target.test", "target-1"),
    )

    with pytest.raises(ValueError, match="output_file must remain"):
        bundle_tool.client_bundle_inventory(
            "artifact:artifacts/app.js",
            "../outside.json",
            "artifacts/manifest.json",
        )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/api/users", True),
        ("/assets/app.js", False),
        ("https://example.test/api/users", False),
        ("//example.test/api/users", False),
        ("relative-route", False),
    ],
)
def test_client_bundle_inventory_filters_non_route_literals(path, expected):
    assert bundle_tool._is_candidate_route(path) is expected


def test_client_bundle_inventory_reports_webcrack_failures(monkeypatch):
    monkeypatch.setattr(bundle_tool.shutil, "which", lambda _command: "/usr/bin/webcrack")
    monkeypatch.setattr(
        bundle_tool.subprocess,
        "run",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("missing executable")),
    )

    assert bundle_tool._format_bundle_with_webcrack("bundle.js") == (None, "failed")


def test_client_bundle_inventory_rejects_empty_output_path():
    with pytest.raises(ValueError, match="output_file is required"):
        bundle_tool._operation_output_path("")


def test_client_bundle_inventory_rejects_unresolved_target(monkeypatch, tmp_path: Path):
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "app.js").write_text("const api = '/api/products';", encoding="utf-8")
    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(bundle_tool, "resolve_inventory_target", lambda *_args: ("not-a-url", "target-1"))

    with pytest.raises(ValueError, match="registered HTTP"):
        bundle_tool.client_bundle_inventory(
            "artifact:artifacts/app.js",
            "artifacts/extraction.json",
            "artifacts/manifest.json",
            target="configured-target",
        )


@pytest.mark.parametrize("formatted", [False, True])
def test_bundle_operations_survive_direct_and_saved_artifact_conversion(monkeypatch, tmp_path, formatted):
    from modules.tools import recon_inventory_manifest as converter

    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(bundle_tool, "resolve_inventory_target", lambda *_args: ("https://target.test", "target-1"))
    monkeypatch.setattr(converter, "resolve_inventory_target", lambda *_args: ("https://target.test", "target-1"))
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    source = '''const api={file:"/api/file",email:"/api/email"};
function send(config){
 const normalized=typeof config==="string"?{url:config}:config;
 return client.request(normalized).then(result=>result.data).catch(error=>error);
}
send({url:`${api.file}/raw?path=${path}`,method:"GET"});
send({url:`${api.file}/raw?path=${path}`,method:"PUT",data:content});
send({url:`${api.email}/sendSupportEmail?name=${name}&to=${to}&subject=${subject}&content=${content}`,method:"GET"});
function uncertain(config){if(enabled)return client.request(config)}
uncertain({url:`${api.email}/candidate`,method:"POST"});'''
    (artifacts / "app.js").write_text(source.replace("\n", ""))
    monkeypatch.setattr(bundle_tool, "_format_bundle_with_webcrack",
                        lambda _path: (source.encode(), "formatted") if formatted else (None, "unavailable"))
    result = json.loads(bundle_tool.client_bundle_inventory(
        "artifact:artifacts/app.js", "artifacts/extraction.json", "artifacts/direct.json"))
    assert result["request_operation_count"] == 3
    assert result["request_analysis_status"] == "complete"
    assert "not that all requests were resolved" in result["request_analysis_note"]
    converter.recon_output_to_inventory_manifest(
        source_artifact="artifact:artifacts/extraction.json", source_format="client_bundle_inventory",
        output_file="artifacts/reconverted.json", target="https://target.test", target_id="target-1")
    direct = json.loads((artifacts / "direct.json").read_text())
    reconverted = json.loads((artifacts / "reconverted.json").read_text())
    for manifest in [direct, reconverted]:
        endpoint = next(i for i in manifest["items"] if i["value"] == "https://target.test/api/file/raw")
        interaction = endpoint["attributes"]["interaction"]
        assert interaction["operations"] == ["GET"]
        file_usages = [i["attributes"]["request_usage"] for i in manifest["items"]
                       if i["value"] == endpoint["value"]]
        assert {usage["method"] for usage in file_usages} == {"GET", "PUT"}
        assert interaction["operation_provenance"] == "inferred"
        assert endpoint["attributes"]["request_usage"]["parameters"][0]["name"] == "path"
        email = next(i for i in manifest["items"] if i["value"] == "https://target.test/api/email/sendSupportEmail")
        assert email["attributes"]["interaction"]["operations"] == ["GET"]
        assert {i["name"] for i in email["attributes"]["interaction"]["inputs"]} == {
            "name", "to", "subject", "content",
        }
        assert not any(i["value"] == "https://target.test/api/email/candidate" for i in manifest["items"])
        assert any(gap.get("callee") == "uncertain" and gap.get("candidate", {}).get("url") == "/api/email/candidate"
                   for gap in manifest["unassessed_gaps"])
        merged = converter._merge_inventory_manifests([("artifact:artifacts/source.json", manifest),
                                                      ("artifact:artifacts/second.json", manifest)])
        assert len([i for i in merged["items"] if i["value"] == endpoint["value"]]) == 2
        assert any(gap.get("callee") == "uncertain" for gap in merged["unassessed_gaps"])


@pytest.mark.parametrize("valid", [True, False])
def test_bundle_context_provenance_requires_matching_source_hash(tmp_path, monkeypatch, valid):
    import hashlib

    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(bundle_tool, "resolve_inventory_target", lambda *_: ("https://target.test", "target-1"))
    monkeypatch.setattr(bundle_tool, "_format_bundle_with_webcrack", lambda *_: (None, "unavailable"))
    (tmp_path / "artifacts").mkdir()
    source = tmp_path / "artifacts/app.js"
    source.write_text('fetch("/api/file?path=a.txt")')
    source.with_name("app.js.context.json").write_text(json.dumps({
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest() if valid else "mismatch",
        "discovery_context": {"mode": "authenticated", "credential_id": "A"},
    }))
    bundle_tool.client_bundle_inventory(
        "artifact:artifacts/app.js", "artifacts/extraction.json", "artifacts/inventory.json",
    )
    payload = json.loads((tmp_path / "artifacts/extraction.json").read_text())
    assert payload["discovery_context"]["mode"] == ("authenticated" if valid else "unknown")


@pytest.mark.parametrize("formatted", [True, False])
def test_request_locations_bind_to_exact_analysis_bytes(monkeypatch, tmp_path, formatted):
    import hashlib

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    original = b'fetch("/api/raw")'
    analyzed = '/* café */\nfetch("/api/formatted");\nfetch(dynamicPath);'.encode()
    (artifacts / "app.js").write_bytes(original)
    _operation_root(monkeypatch, tmp_path)
    monkeypatch.setattr(bundle_tool, "resolve_inventory_target", lambda *_: ("https://target.test", "target-1"))
    monkeypatch.setattr(bundle_tool, "_format_bundle_with_webcrack",
                        lambda _: (analyzed, "formatted") if formatted else (None, "unavailable"))
    bundle_tool.client_bundle_inventory("artifact:artifacts/app.js", "artifacts/extracted.json",
                                        "artifacts/manifest.json")
    payload = json.loads((artifacts / "extracted.json").read_text())
    expected = analyzed if formatted else original
    entries = payload["operations"] + payload["unresolved_requests"]
    assert entries
    for entry in entries:
        assert entry["analysis_sha256"] == hashlib.sha256(expected).hexdigest()
        assert entry["analysis_artifact"] == payload["analysis_artifact"]
        location = entry["source_location"]
        assert entry["source_excerpt"] == expected[location["start_byte"]:location["end_byte"]].decode()
