import pytest
import yaml

from modules.tools import optional_tool_selection as selection
from modules.tools.memory import (
    AcceptanceBasis,
    AcceptanceContract,
    AcceptanceCriterion,
    EvidenceRequirement,
    Task,
)


def _task(
    *, output_kind="artifact", evidence_kind="artifact", recovery_context=None, kind="standard", auth_context=None
):
    return Task(
        task_uid="task-1",
        title="Bounded task",
        objective="Produce the declared output",
        phase=1,
        status="pending",
        kind=kind,
        auth_context=auth_context or {},
        recovery_context=recovery_context or {},
        acceptance=AcceptanceContract(
            mode="outcome",
            basis=AcceptanceBasis(
                kind="procedure",
                description="Bounded procedure",
                source_refs=["target:target-1"],
                procedure={
                    "methods": ["analyze"],
                    "limits": {"max_items": 1},
                    "stop_condition": "first_limit_reached",
                    "gap_policy": "record_unassessed",
                    "output_kind": output_kind,
                },
            ),
            criteria=[
                AcceptanceCriterion(
                    id="criterion-1",
                    description="Store the declared output",
                    evidence_requirements=[EvidenceRequirement(kind=evidence_kind)],
                )
            ],
        ),
    )


def _snapshot_task(*, evidence_kind):
    return Task(
        task_uid="snapshot-task",
        title="Snapshot task",
        objective="Assess the frozen snapshot",
        phase=1,
        status="pending",
        acceptance=AcceptanceContract(
            mode="outcome",
            basis=AcceptanceBasis(
                kind="snapshot",
                description="Frozen task input",
                source_refs=["artifact:artifacts/input.json"],
            ),
            criteria=[
                AcceptanceCriterion(
                    id="criterion-1",
                    description="Store the declared output",
                    evidence_requirements=[EvidenceRequirement(kind=evidence_kind)],
                )
            ],
        ),
    )


def test_required_optional_tools_match_inventory_output_or_evidence():
    expected = [
        "recon_output_to_inventory_manifest",
        "specialized_recon_orchestrator",
        "auth_chain_analyzer",
    ]
    assert (
        selection.required_optional_tool_names(
            _task(output_kind="inventory_manifest", evidence_kind="inventory_manifest")
        )
        == expected
    )
    assert selection.required_optional_tool_names(_snapshot_task(evidence_kind="inventory_manifest")) == expected


def test_required_optional_tools_ignore_generic_artifact_contracts():
    assert selection.required_optional_tool_names(_task()) == []


def test_client_side_api_workstream_requires_bundle_inventory_tool():
    task = _task(
        recovery_context={"phase_task_contract": {"workstream": "client_side_api"}},
    )

    assert selection.required_optional_tool_names(task) == [
        "client_bundle_inventory",
        "api_manifest_inventory",
        "mapping_fetch_artifact",
    ]


def test_other_workstreams_do_not_require_bundle_inventory_tool():
    task = _task(
        recovery_context={"phase_task_contract": {"workstream": "auth_workflow"}},
    )

    assert selection.required_optional_tool_names(task) == []


def test_authenticated_validation_tasks_receive_only_opaque_request_tool():
    task = _task(
        kind="finding_validation",
        auth_context={"mode": "authenticated", "credential_ids": ["credential-1"]},
    )

    names = selection.required_optional_tool_names(task)

    assert names == ["authenticated_http_request"]
    assert "refresh_authenticated_context" in selection.credential_tool_names()
    auth_agent_names = selection.authentication_agent_optional_tool_names(task)
    assert "checkout_credential" in auth_agent_names
    assert "set_task_auth_context" not in auth_agent_names
    assert "prepare_login_form_authentication" not in auth_agent_names
    assert "capture_browser_authenticated_context" in auth_agent_names
    assert "authenticated_http_request" not in auth_agent_names
    assert "query_credentials" not in auth_agent_names
    assert "store_credential" not in auth_agent_names
    assert "browser_get_cookies" not in auth_agent_names
    assert "browser_evaluate_js" not in auth_agent_names
    assert "store_credential" not in names


def test_future_checkout_consumer_requires_registered_mode_and_controller_grant(monkeypatch):
    monkeypatch.setattr(
        selection, "_AUTHENTICATION_TOOL_ACCESS_MODES", dict(selection._AUTHENTICATION_TOOL_ACCESS_MODES)
    )
    selection.register_authentication_tool_access("future_auth_consumer", "checkout")
    task = _task(
        recovery_context={"controller_credential_access": {"mode": "checkout", "tools": ["future_auth_consumer"]}}
    )

    assert selection.required_optional_tool_names(_task()) == []
    assert selection.required_optional_tool_names(task) == ["checkout_credential", "future_auth_consumer"]
    assert "future_auth_consumer" in selection.credential_tool_names()
    assert selection.authentication_tool_access_mode("future_auth_consumer") == "checkout"


def test_future_context_consumer_is_granted_without_checkout(monkeypatch):
    monkeypatch.setattr(
        selection, "_AUTHENTICATION_TOOL_ACCESS_MODES", dict(selection._AUTHENTICATION_TOOL_ACCESS_MODES)
    )
    selection.register_authentication_tool_access("future_context_consumer", "context")
    task = _task(
        recovery_context={"controller_credential_access": {"mode": "context", "tools": ["future_context_consumer"]}}
    )

    assert selection.required_optional_tool_names(task) == ["future_context_consumer"]
    assert "checkout_credential" not in selection.required_optional_tool_names(task)


@pytest.mark.parametrize(
    "grant, message",
    [
        ({"mode": "unknown", "tools": ["future_auth_consumer"]}, "context or checkout mode"),
        ({"mode": "checkout", "tools": ["unknown_tool"]}, "unregistered tool"),
        ({"mode": "checkout", "tools": ["authenticated_http_request"]}, "unregistered tool"),
        ({"mode": "checkout", "tools": []}, "requires tool names"),
    ],
)
def test_controller_checkout_grant_rejects_invalid_or_unregistered_tools(grant, message):
    task = _task(recovery_context={"controller_credential_access": grant})

    with pytest.raises(ValueError, match=message):
        selection.required_optional_tool_names(task)


def test_authentication_tool_access_registration_rejects_invalid_and_conflicting_modes(monkeypatch):
    monkeypatch.setattr(
        selection, "_AUTHENTICATION_TOOL_ACCESS_MODES", dict(selection._AUTHENTICATION_TOOL_ACCESS_MODES)
    )

    with pytest.raises(ValueError, match="consumer tool name"):
        selection.register_authentication_tool_access("checkout_credential", "checkout")
    with pytest.raises(ValueError, match="unsupported authentication tool access mode"):
        selection.register_authentication_tool_access("future_auth_consumer", "invalid")
    selection.register_authentication_tool_access("future_auth_consumer", "checkout")
    with pytest.raises(ValueError, match="cannot change"):
        selection.register_authentication_tool_access("future_auth_consumer", "context")


def test_credential_provisioning_selects_interactive_browser_tools_only():
    task = _task(
        recovery_context={"conditional_phase": {"kind": "credential_provisioning"}},
    )

    names = selection.required_optional_tool_names(task)

    assert set(selection.CREDENTIAL_PROVISIONING_BROWSER_TOOL_NAMES).issubset(names)
    assert "generate_password" in names
    assert "generate_registration_email" in names
    assert "store_credential" in names
    assert "query_credentials" not in names
    assert "checkout_credential" not in names
    assert "mark_credential_status" not in names
    assert "browser_set_headers" not in names


def test_other_credential_tasks_do_not_select_provisioning_browser_tools():
    task = _task(
        recovery_context={"phase_task_contract": {"workstream": "authenticated_credential_coverage"}},
    )

    names = selection.required_optional_tool_names(task)

    assert not set(selection.CREDENTIAL_PROVISIONING_BROWSER_TOOL_NAMES).intersection(names)


def test_optional_tool_selection_catalog_rejects_invalid_rule(monkeypatch, tmp_path):
    catalog = tmp_path / "optional_tool_selection.yaml"
    catalog.write_text("version: 1\nrules:\n  - id: invalid\n    output_kinds: [unknown]\n    tools: [tool]\n")
    monkeypatch.setattr(selection, "_CATALOG_PATH", catalog)

    try:
        selection.load_optional_tool_selection_rules()
    except ValueError as error:
        assert "invalid" in str(error)
    else:
        raise AssertionError("invalid optional tool selection rule was accepted")


@pytest.mark.parametrize(
    "content, error_type, message",
    [
        ("version: 2\nrules: []\n", ValueError, "version 1"),
        ("version: 1\nrules: invalid\n", TypeError, "must be a list"),
        ("version: 1\nrules: [invalid]\n", TypeError, "must be objects"),
    ],
)
def test_optional_tool_selection_catalog_rejects_invalid_catalog_shapes(
    monkeypatch, tmp_path, content, error_type, message
):
    catalog = tmp_path / "optional_tool_selection.yaml"
    catalog.write_text(content, encoding="utf-8")
    monkeypatch.setattr(selection, "_CATALOG_PATH", catalog)

    with pytest.raises(error_type, match=message):
        selection.load_optional_tool_selection_rules()


def test_optional_tool_selection_catalog_wraps_reader_and_yaml_errors(monkeypatch, tmp_path):
    missing_catalog = tmp_path / "missing.yaml"
    monkeypatch.setattr(selection, "_CATALOG_PATH", missing_catalog)

    with pytest.raises(ValueError, match="unavailable"):
        selection.load_optional_tool_selection_rules()

    monkeypatch.setattr(selection.yaml, "safe_load", lambda _content: (_ for _ in ()).throw(yaml.YAMLError("bad yaml")))
    with pytest.raises(ValueError, match="unavailable"):
        selection.load_optional_tool_selection_rules()


def test_optional_tool_selection_catalog_strips_and_deduplicates_tool_names(monkeypatch, tmp_path):
    catalog = tmp_path / "optional_tool_selection.yaml"
    catalog.write_text(
        """version: 1
rules:
  - id: scoped-tool
    output_kinds: [artifact]
    evidence_requirement_kinds: []
    tools: [" analyzer ", analyzer]
""",
        encoding="utf-8",
    )
    monkeypatch.setattr(selection, "_CATALOG_PATH", catalog)

    assert selection.load_optional_tool_selection_rules() == [
        {
            "id": "scoped-tool",
            "output_kinds": frozenset({"artifact"}),
            "evidence_requirement_kinds": frozenset(),
            "tools": ("analyzer",),
        }
    ]


def test_authenticated_mapping_receives_opaque_tool_adapter_without_checkout():
    from types import SimpleNamespace

    task = SimpleNamespace(
        kind="standard",
        auth_context={"mode": "authenticated", "credential_ids": ["A"]},
        recovery_context={"phase_task_contract": {"workstream": "client_side_api"}},
    )
    names = selection.required_optional_tool_names(task)
    assert "authenticated_mapping_tool" in names
    assert "mapping_fetch_artifact" in names
    assert "api_manifest_inventory" in names
    assert "checkout_credential" not in names


def test_runtime_authentication_tools_follow_mapping_metadata():
    from types import SimpleNamespace

    tools = {"prepare_mapping_authentication", "invoke_authenticated_tool"}
    for workstream in ("client_side_api", "bounded_crawl", "user_supplied_discovery"):
        task = SimpleNamespace(kind="standard", auth_context={"mode": "authenticated"}, recovery_context={
            "phase_task_contract": {"task_role": "mapping", "workstream": workstream},
        })
        assert tools.issubset(selection.required_optional_tool_names(task))
        assert "checkout_credential" not in selection.required_optional_tool_names(task)
    task.auth_context = {"mode": "anonymous"}
    assert not tools.intersection(selection.required_optional_tool_names(task))
