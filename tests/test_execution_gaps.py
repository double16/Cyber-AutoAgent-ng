"""Execution-gap declarations never substitute for controller proof."""
from types import SimpleNamespace

import pytest

from modules.tools.execution_gaps import (
    execution_gap_identity_snapshot,
    frozen_execution_gap_identities,
    validate_execution_gaps,
    withheld_execution_reason,
)


def task_and_gap():
    requirement = SimpleNamespace(id="execute", item_ids=["item"])
    task = SimpleNamespace(
        auth_context={}, recovery_context={"phase_task_contract": {"task_role": "mapping"}},
        acceptance=SimpleNamespace(criteria=[SimpleNamespace(execution_requirements=[requirement])]),
    )
    gap = dict(requirement_id="execute", item_id="item", identity="anonymous", reason="unsafe_to_execute",
               explanation="No bounded execution available", evidence_ref="artifact:artifacts/contract.json")
    return task, gap


def test_gap_validation_and_resolution():
    task, gap = task_and_gap()
    assert validate_execution_gaps(task, [gap, gap]) == [gap]
    assert withheld_execution_reason(task) == ""
    task.recovery_context["execution_gaps"] = [gap]
    assert "unsafe_to_execute" in withheld_execution_reason(task)
    task.recovery_context["execution_evidence_receipts"] = {"execute": ["artifact:proof"]}
    assert withheld_execution_reason(task) == ""
    task.auth_context = {"credential_ids": ["user"]}
    gap.update(identity="user", reason="identity_unavailable")
    assert validate_execution_gaps(task, [gap]) == [gap]
    task.recovery_context["authentication_setup"] = {"credential_ids": ["second"]}
    task.recovery_context["execution_evidence_receipts"] = {}
    assert withheld_execution_reason(task) == ""


@pytest.mark.parametrize("field,value", [
    ("requirement_id", "other"), ("item_id", "other"), ("identity", "other"),
    ("reason", "other"), ("explanation", ""), ("reason", None),
])
def test_invalid_gap(field, value):
    task, gap = task_and_gap()
    gap[field] = value
    with pytest.raises(ValueError):
        validate_execution_gaps(task, [gap])


def test_invalid_shape_and_non_mapping():
    task, gap = task_and_gap()
    with pytest.raises(ValueError):
        validate_execution_gaps(task, [{}])
    task.recovery_context = {}
    with pytest.raises(ValueError):
        validate_execution_gaps(task, [gap])


@pytest.mark.parametrize("item", ["http-request", "network-service", "filesystem-object"])
def test_gap_handling_is_subject_neutral(item):
    task, gap = task_and_gap()
    task.acceptance.criteria[0].execution_requirements[0].item_ids = [item]
    gap["item_id"] = item
    task.recovery_context["execution_gaps"] = validate_execution_gaps(task, [gap])
    assert item in withheld_execution_reason(task)
    task.acceptance.criteria[0].execution_requirements[0].item_ids.append("another-assigned-item")
    assert withheld_execution_reason(task) == ""


def test_unavailable_role_is_not_anonymous_coverage():
    task, gap = task_and_gap()
    task.recovery_context["authentication_requirement"] = {"roles": ["user"]}
    with pytest.raises(ValueError, match="identity is not assigned"):
        validate_execution_gaps(task, [gap])
    gap.update(identity="role:user", reason="identity_unavailable")
    assert validate_execution_gaps(task, [gap]) == [gap]


def test_gap_error_names_frozen_requirement_and_allowed_item_ids():
    task, gap = task_and_gap()
    gap["item_id"] = "invented"
    with pytest.raises(ValueError) as caught:
        validate_execution_gaps(task, [gap])
    message = str(caught.value)
    assert "requirement_id" in message and "item_id" in message
    assert "'execute'" in message and "'item'" in message
    assert "invented" in message
    assert "evidence_ref" in message


def test_gap_error_names_unknown_requirement_ids():
    task, gap = task_and_gap()
    gap["requirement_id"] = "other"
    with pytest.raises(ValueError, match=r"requirement_id.*'execute'"):
        validate_execution_gaps(task, [gap])


def test_gap_error_names_supplied_and_assigned_credential_identities():
    task, gap = task_and_gap()
    task.auth_context = {"credential_ids": ["zeta", "alpha"]}
    task.recovery_context["authentication_setup"] = {"credential_ids": ["second"]}
    gap["identity"] = "invented"
    with pytest.raises(ValueError) as caught:
        validate_execution_gaps(task, [gap])
    message = str(caught.value)
    assert "identity is not assigned" in message
    assert "'invented'" in message
    assert "['alpha', 'second', 'zeta']" in message


def test_gap_error_names_role_identities_and_supplied_identity():
    task, gap = task_and_gap()
    task.recovery_context["authentication_requirement"] = {"roles": ["reviewer", "user"]}
    with pytest.raises(ValueError) as caught:
        validate_execution_gaps(task, [gap])
    message = str(caught.value)
    assert "identity is not assigned" in message
    assert "'anonymous'" in message
    assert "['role:reviewer', 'role:user']" in message


def test_gap_error_names_anonymous_when_no_credentials_or_roles():
    task, gap = task_and_gap()
    gap["identity"] = "invented"
    with pytest.raises(ValueError) as caught:
        validate_execution_gaps(task, [gap])
    assert "'invented'" in str(caught.value)
    assert "['anonymous']" in str(caught.value)


def test_gap_error_names_allowed_identities_used_not_current_assignment():
    task, gap = task_and_gap()
    task.auth_context = {"credential_ids": ["current"]}
    gap["identity"] = "invented"
    with pytest.raises(ValueError) as caught:
        validate_execution_gaps(task, [gap], allowed_identities={"frozen-user", "frozen-admin"})
    message = str(caught.value)
    assert "'invented'" in message
    assert "['frozen-admin', 'frozen-user']" in message
    assert "'current'" not in message


@pytest.mark.parametrize("allowed_identities", [
    ["frozen-user", "frozen-admin"],
    ("frozen-admin", "frozen-user"),
])
def test_validate_execution_gaps_accepts_list_and_tuple_allowed_identities(allowed_identities):
    task, gap = task_and_gap()
    task.auth_context = {"credential_ids": ["current"]}
    gap.update(identity="frozen-user")
    assert validate_execution_gaps(task, [gap], allowed_identities=allowed_identities) == [gap]


def test_non_dict_gap_error_names_required_fields():
    task, _gap = task_and_gap()
    with pytest.raises(ValueError, match="requirement_id.*item_id.*evidence_ref"):
        validate_execution_gaps(task, ["not-a-dict"])


def test_gap_error_names_missing_and_extra_fields():
    task, gap = task_and_gap()
    del gap["evidence_ref"]
    gap["extra"] = "x"
    with pytest.raises(ValueError) as caught:
        validate_execution_gaps(task, [gap])
    assert "missing: evidence_ref" in str(caught.value)
    assert "extra: extra" in str(caught.value)


def test_interactive_discovery_task_may_record_gaps_without_mapping_contract():
    task, gap = task_and_gap()
    task.recovery_context = {"interactive_discovery": {"url": "https://site.test/ui"}}
    task.acceptance.criteria[0].execution_requirements[0].item_ids = []
    task.acceptance.criteria[0].execution_requirements[0].subject_ref = "https://site.test/ui"
    gap.update(item_id="https://site.test/ui", reason="limit_exhausted")
    assert validate_execution_gaps(task, [gap]) == [gap]


def test_empty_gaps_return_empty_reason():
    task, _gap = task_and_gap()
    assert withheld_execution_reason(task) == ""
    task.recovery_context["execution_gaps"] = []
    assert withheld_execution_reason(task) == ""


def test_stale_persisted_gap_after_auth_narrowing_returns_reason_without_raising():
    task, gap = task_and_gap()
    task.auth_context = {"credential_ids": ["user"]}
    gap.update(identity="user", reason="identity_unavailable")
    task.recovery_context["execution_gaps"] = validate_execution_gaps(task, [gap])
    assert "identity_unavailable" in withheld_execution_reason(task)
    # Auth assignment narrows after recording, as when a credential subset applies.
    task.auth_context = {"credential_ids": ["other"]}
    stored = [dict(stored) for stored in task.recovery_context["execution_gaps"]]
    reason = withheld_execution_reason(task)
    assert reason
    assert "'user'" in reason
    assert "'other'" in reason
    assert task.recovery_context["execution_gaps"] == stored
    with pytest.raises(ValueError, match="identity is not assigned"):
        validate_execution_gaps(task, task.recovery_context["execution_gaps"])


def test_stale_persisted_gap_after_authentication_setup_narrowing():
    task, gap = task_and_gap()
    task.recovery_context["authentication_setup"] = {"credential_ids": ["second"]}
    gap.update(identity="second")
    task.recovery_context["execution_gaps"] = validate_execution_gaps(task, [gap])
    assert "unsafe_to_execute" in withheld_execution_reason(task)
    task.recovery_context["authentication_setup"] = {"credential_ids": ["current"]}
    reason = withheld_execution_reason(task)
    assert reason
    assert "'second'" in reason and "'current'" in reason


def test_malformed_persisted_gap_returns_reason_without_raising():
    task, _gap = task_and_gap()
    task.recovery_context["execution_gaps"] = ["not-a-dict"]
    reason = withheld_execution_reason(task)
    assert reason
    assert "not-a-dict" in reason
    assert "'anonymous'" in reason
    assert task.recovery_context["execution_gaps"] == ["not-a-dict"]
    task.recovery_context["execution_gaps"] = "not-a-list"
    reason = withheld_execution_reason(task)
    assert reason
    assert "not-a-list" in reason


def test_persisted_gap_with_unknown_item_returns_reason_without_raising():
    task, gap = task_and_gap()
    task.recovery_context["execution_gaps"] = validate_execution_gaps(task, [gap])
    task.recovery_context["execution_gaps"][0]["item_id"] = "invented"
    reason = withheld_execution_reason(task)
    assert reason
    assert "invented" in reason
    assert "'anonymous'" in reason


def test_frozen_snapshot_validates_gap_after_auth_narrowing():
    task, gap = task_and_gap()
    task.auth_context = {"credential_ids": ["user"]}
    gap.update(identity="user", reason="identity_unavailable")
    task.recovery_context["execution_gaps"] = validate_execution_gaps(task, [gap])
    task.recovery_context["frozen_execution_gap_identities"] = execution_gap_identity_snapshot(task)
    assert task.recovery_context["frozen_execution_gap_identities"] == ["user"]
    task.auth_context = {"credential_ids": ["other"]}
    assert validate_execution_gaps(
        task, task.recovery_context["execution_gaps"], allowed_identities={"user"},
    ) == task.recovery_context["execution_gaps"]
    reason = withheld_execution_reason(task)
    assert "identity_unavailable" in reason
    assert "could not be re-validated" not in reason


def test_frozen_snapshot_is_authoritative_not_unioned_with_current():
    task, gap = task_and_gap()
    gap.update(identity="other", reason="identity_unavailable")
    task.auth_context = {"credential_ids": ["other"]}
    task.recovery_context["frozen_execution_gap_identities"] = ["user"]
    task.recovery_context["execution_gaps"] = [gap]
    reason = withheld_execution_reason(task)
    assert "could not be re-validated" in reason
    assert "'other'" in reason


def test_frozen_snapshot_does_not_weaken_new_submissions():
    task, gap = task_and_gap()
    task.auth_context = {"credential_ids": ["current"]}
    task.recovery_context["frozen_execution_gap_identities"] = ["user", "current"]
    gap.update(identity="user")
    with pytest.raises(ValueError, match="identity is not assigned"):
        validate_execution_gaps(task, [gap])
    gap.update(identity="current")
    assert validate_execution_gaps(task, [gap]) == [gap]


def test_identity_snapshot_unions_frozen_and_current():
    task, _gap = task_and_gap()
    assert execution_gap_identity_snapshot(task) == ["anonymous"]
    task.recovery_context["frozen_execution_gap_identities"] = ["old"]
    task.auth_context = {"credential_ids": ["new"]}
    assert execution_gap_identity_snapshot(task) == ["new", "old"]
    assert frozen_execution_gap_identities(task) == {"old"}


@pytest.mark.parametrize("stored", [None, [], "user", [1], [""]])
def test_malformed_frozen_snapshot_falls_back_to_current(stored):
    task, gap = task_and_gap()
    if stored is not None:
        task.recovery_context["frozen_execution_gap_identities"] = stored
    assert frozen_execution_gap_identities(task) is None
    task.recovery_context["execution_gaps"] = [gap]
    assert "unsafe_to_execute" in withheld_execution_reason(task)
    task.auth_context = {"credential_ids": ["other"]}
    assert "could not be re-validated" in withheld_execution_reason(task)


@pytest.mark.parametrize("subject", ["https://site.test/ui", "tcp://site.test:443", "/workspace/source"])
def test_subject_only_limit_gap(subject):
    task, gap = task_and_gap()
    requirement = task.acceptance.criteria[0].execution_requirements[0]
    requirement.item_ids = []
    requirement.subject_ref = subject
    gap.update(item_id=subject, reason="limit_exhausted")
    task.recovery_context["execution_gaps"] = validate_execution_gaps(task, [gap])
    assert subject in withheld_execution_reason(task)
    gap["item_id"] = "invented"
    with pytest.raises(ValueError, match="frozen requirement"):
        validate_execution_gaps(task, [gap])
