"""Role discovery does not require credentials."""

import pytest
from pydantic import ValidationError

from modules.authentication_requirements import RoleDeclaration


def test_role_declaration_retains_evidence_without_identity():
    declaration = RoleDeclaration(role=" admin ", evidence_refs=["artifact:contract.json"] * 2)
    assert declaration.model_dump() == {"role": "admin", "evidence_refs": ["artifact:contract.json"]}


@pytest.mark.parametrize("role,refs", [(" ", ["artifact:a"]), ("admin", []), ("admin", ["https://test"])])
def test_role_declaration_rejects_invalid_evidence(role, refs):
    with pytest.raises(ValidationError):
        RoleDeclaration(role=role, evidence_refs=refs)


def test_duplicate_roles_merge_all_provenance():
    from modules.authentication_requirements import normalize_role_declarations

    assert normalize_role_declarations([
        {"role": "admin", "evidence_refs": ["artifact:contract.json"]},
        {"role": "admin", "evidence_refs": ["artifact:client.js"]},
    ]) == [{"role": "admin", "evidence_refs": ["artifact:client.js", "artifact:contract.json"]}]
    assert normalize_role_declarations([]) == []


@pytest.mark.parametrize("reference", ["artifact:", "artifact_id: ", "memory:1"])
def test_role_declaration_requires_nonempty_artifact_reference(reference):
    with pytest.raises(ValidationError):
        RoleDeclaration(role="admin", evidence_refs=[reference])
