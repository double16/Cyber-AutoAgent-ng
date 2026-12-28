"""Explicit operation-support judgments used by comparison evaluator fixtures."""


import json
import re

from modules.tools.memory import canonical_artifact_reference


def operation_support(outcome, evidence_refs):
    return {
        "status": "established" if outcome == "supported" else "unestablished",
        "basis": "observed_intended_behavior" if outcome == "supported" else "unestablished",
        "evidence_refs": evidence_refs,
    }

def comparison_wire_runner(runner):
    """Make fixture decisions speak the actual invocation-bound model contract."""
    def run(role, prompt, *args):
        result = runner(role, prompt, *args)
        if role != "task_evaluator":
            return result
        mapping = {
            ref: key for key, ref in re.findall(r"^  (ev:[^,]+),([^,]+),(?:true|false)$", prompt, re.MULTILINE)
        }
        payload = json.loads(result) if isinstance(result, str) else result
        assessment = payload.get("comparison_assessment") or {}
        for record, fields in (
            (assessment, ("operation_evidence_refs", "comparison_evidence_refs")),
            (assessment.get("operation_support") or {}, ("evidence_refs", "policy_evidence_refs")),
        ):
            for name in fields:
                record[name] = [
                    mapping.get(canonical_artifact_reference(value), value) for value in record.get(name, [])
                ]
        return json.dumps(payload) if isinstance(result, str) else payload
    return run
