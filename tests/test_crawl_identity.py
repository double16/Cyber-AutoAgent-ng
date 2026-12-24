"""Authenticated discovery proof is controller provenance, independent of result wording."""

from types import SimpleNamespace

import pytest

from modules.handlers.tool_recovery import ToolOutcomeJournal
from modules.operation_plugins.web.crawl_identity import authenticated_crawl_candidates


@pytest.mark.parametrize("case", ["valid", "anonymous", "wrong_credential", "wrong_task", "wrong_operation",
                                  "non_crawl", "unknown_shell", "unknown_native"])
def test_identity_filter_binds_owner_and_capability(case):
    journal = ToolOutcomeJournal()
    tool = "unknown-mcp" if case == "unknown_native" else "shell"
    identity = {"operation_id": "OP", "task_uid": "task", "credential_id": "A", "target": "https://site.test",
                "input": {"command": "crawler -u https://site.test -H private-headers"}}
    if case.startswith("wrong_"):
        identity[{"wrong_credential": "credential_id", "wrong_task": "task_uid",
                  "wrong_operation": "operation_id"}[case]] = "different"
    outcome = journal.append(tool_use_id="call", tool_name=tool, success=True, correctable=False,
                             tool_input={}, output={"artifact_ref": "artifact:artifacts/crawl.json"},
                             invocation_context={"authentication": [identity]} if case != "anonymous" else None)
    task = SimpleNamespace(task_uid="task", auth_context={"credential_ids": ["A"]})
    caps = frozenset() if case.startswith("unknown") else frozenset({"request" if case == "non_crawl" else "crawl"})
    matched = authenticated_crawl_candidates(task, [(outcome, caps)], "OP", lambda _: caps)
    assert bool(matched) == (case in {"valid", "unknown_native"})
    if matched:
        assert matched[0][0].structured_input == identity["input"]
        assert matched[0][0].output_summary == outcome.output_summary
        assert matched[0][0].artifact_refs == ("artifact:artifacts/crawl.json",)
    # A copy is retained; callers cannot rewrite frozen controller context after recording.
    identity["credential_id"] = "mutated"
    if outcome.invocation_context:
        assert outcome.invocation_context["authentication"][0]["credential_id"] != "mutated"


def test_shell_identity_proof_does_not_borrow_capabilities_from_another_command():
    journal = ToolOutcomeJournal()
    outcome = journal.append(tool_use_id="call", tool_name="shell", success=True, correctable=False,
                             tool_input={"command": "probe -H private-headers && crawler https://site.test"},
                             output="ok",
                             invocation_context={"authentication": [{
                                 "operation_id": "OP", "task_uid": "task", "credential_id": "A",
                                 "input": {"command": "probe -H private-headers"},
                             }]})
    task = SimpleNamespace(task_uid="task", auth_context={"credential_ids": ["A"]})
    def capabilities(bound):
        return frozenset({"crawl"}) if "crawler" in bound.input_summary else frozenset({"request"})

    result = authenticated_crawl_candidates(task, [(outcome, frozenset({"crawl"}))], "OP", capabilities)
    assert not result


@pytest.mark.parametrize("headers,params,sources,expected", [
    ({"Authorization": "token"}, {}, {"/headers"}, True),
    ({"Authorization": "token"}, {}, {"/header_lines"}, True),
    ({"Authorization": "token"}, {}, {"/headers/Authorization"}, True),
    ({"Authorization": "token"}, {}, {"/cookie"}, False),
    ({"Cookie": "session=A"}, {}, {"/cookie"}, True),
    ({"Cookie": "session=A"}, {}, {"/cookies"}, True),
    ({"Cookie": "session=A", "Authorization": "token"}, {}, {"/cookie"}, False),
    ({"Cookie": "session=A", "Authorization": "token"}, {}, {"/cookie", "/headers/Authorization"}, True),
    ({}, {"access": "token"}, {"/url"}, True),
    ({}, {"access": "token"}, {"/params/access"}, True),
    ({}, {"access": "token"}, {"/headers"}, False),
    ({"Authorization": "token"}, {"access": "token"}, {"/headers"}, False),
    ({"Authorization": "token"}, {"access": "token"}, {"/headers", "/params"}, True),
    ({}, {}, {"/url"}, False),
])
def test_material_dispatch_requires_complete_authentication_fields(headers, params, sources, expected):
    from modules.operation_plugins.web.crawl_identity import material_sources_complete

    assert material_sources_complete({"headers": headers, "params": params}, sources) is expected
