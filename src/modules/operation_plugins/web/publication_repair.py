"""Task-bound publication submission with controller-owned persistence and acceptance."""

import json
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from strands import tool

from modules.operation_plugins.web.review_facts import validate_publication
from modules.tools.recon_inventory_manifest import _inventory_manifest_output_path, write_inventory_manifest


def submission_schema():
    """Advertise canonical nested fields while preserving extensible inventory metadata."""
    text = {"type": "string", "minLength": 1}
    references = {"type": "array", "items": {"type": "string", "pattern": "^artifact(?:_id)?:"}}
    value = {"type": "object", "required": ["state"], "properties": {
        "state": {"enum": ["literal", "symbolic"]}, "value": {}, "expression": {"type": "string"},
    }, "allOf": [{"if": {"properties": {"state": {"const": "literal"}}},
                   "then": {"required": ["value"]}}]}
    entry = {"type": "object", "required": ["name"], "properties": {
        "name": text, "location": text, "value": value,
    }}
    usage = {"type": "object", "required": ["method", "url"], "properties": {
        "method": text, "url": text, "parameters": {"type": "array", "items": entry},
        "headers": {"type": "array", "items": entry}, "body": {"type": "object"},
    }, "not": {"required": ["query"]}}
    return {"type": "object", "required": ["items", "unassessed_gaps", "summary"], "properties": {
        "summary": text,
        "items": {"type": "array", "items": {"type": "object",
            "required": ["id", "target_id", "kind", "value"], "properties": {
                "id": text, "target_id": text, "kind": text, "value": text,
                "attributes": {"type": "object", "properties": {
                    "request_usage": usage, "input_binding_evidence": references,
                    "source_subject_ids": {"type": "array", "items": text},
                    "usage_evidence": {"type": "array", "items": {"type": "object",
                        "required": ["kind", "source_artifact"], "properties": {
                            "kind": text, "source_artifact": text,
                        }}},
                }},
            }}},
        "unassessed_gaps": {"type": "array", "items": {"type": "object",
            "required": ["item_id", "target_id", "reason"], "properties": {
                "item_id": text, "target_id": text, "reason": text,
            }}},
    }}


class PublicationRepair:
    """Keep validation metadata within one repair; never synthesize tool receipts."""

    def __init__(self, task, recorder, load_manifest, rejected_digests):
        self.task = task
        self.recorder = recorder
        self.load_manifest = load_manifest
        self.rejected_digests = rejected_digests
        self.validated_artifacts = {}
        self.attempts = 0
        self.schema_valid = False
        self.coverage_valid = False
        self.acceptance_recorded = False

    def build_tool(self):
        @tool(inputSchema={"json": submission_schema()})
        def submit_publication_repair(items: list[dict], unassessed_gaps: list[dict], summary: str) -> str:
            """Submit corrected assigned inventory entries or justified gaps using retained evidence.

            Python chooses paths, validates schema and assigned coverage, and records observation
            acceptance. Preserve IDs, targets, provenance and evidence. Return complete corrected
            items, including attributes.request_usage and usage_evidence for resolved requests.
            Literal values use {"state":"literal","value":...}; input_binding_evidence is a list
            of artifact-reference strings, never objects. Gaps retain frozen entries automatically.
            Gaps require exact item_id, target_id and an evidence-backed reason. Two submissions
            are allowed. A successful submission still requires independent semantic review.
            """
            return self.submit(items, unassessed_gaps, summary)

        return submit_publication_repair

    def submit(self, items, unassessed_gaps, summary):
        if self.attempts >= 2:
            raise ValueError("Publication repair submission limit reached; leave unsupported work incomplete")
        self.attempts += 1
        self.acceptance_recorded = False
        self.schema_valid = False
        self.coverage_valid = False
        stage = "schema"
        manifest = {"schema_version": 1, "items": items, "unassessed_gaps": unassessed_gaps}
        path = _inventory_manifest_output_path(f"artifacts/publication_repair_{uuid4().hex}.json")
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        # Preserve invalid submissions too; the validator's staging file is deliberately ephemeral.
        with open(path, "x", encoding="utf-8") as output:
            json.dump(manifest, output, indent=2, sort_keys=True)
        try:
            from jsonschema import Draft202012Validator

            from modules.tools.memory import PublicationValidationError

            errors = sorted(Draft202012Validator(submission_schema()).iter_errors({
                "items": items, "unassessed_gaps": unassessed_gaps, "summary": summary,
            }), key=lambda error: str(error.json_path))
            if errors:
                raise PublicationValidationError("Invalid publication submission fields", [{
                    "field": error.json_path, "reason": error.message, "expected": error.schema,
                } for error in errors])
            if not isinstance(summary, str) or not summary.strip():
                raise ValueError("summary must describe the evidence-backed correction")
            if unassessed_gaps:
                source = self.task.recovery_context.get("inventory_assignment_source", {}).get("reference", "")
                frozen, _ = self.load_manifest(source)
                retained = deepcopy(items)
                for gap in unassessed_gaps:
                    subject, target = gap.get("item_id"), gap.get("target_id")
                    if any(item.get("target_id") == target and (
                        item.get("id") == subject or subject in
                        item.get("attributes", {}).get("source_subject_ids", [])
                    ) for item in retained):
                        continue
                    matches = [deepcopy(item) for item in frozen["items"]
                               if item.get("target_id") == target and (item.get("id") == subject or subject in
                                   item.get("attributes", {}).get("source_subject_ids", []))]
                    if not matches:
                        stage = "coverage"
                        from modules.tools.memory import PublicationValidationError

                        raise PublicationValidationError("Gap requires an available exact frozen assigned entry", [{
                            "field": "unassessed_gaps", "item_id": subject, "target_id": target,
                            "reason": "Frozen assigned entry unavailable",
                        }])
                    retained.extend(matches)
                manifest["items"] = retained
            receipt = write_inventory_manifest(path.removesuffix(".json") + ".validated.json", manifest)
            self.schema_valid = True
            reference, digest = receipt["artifact_ref"], receipt["sha256"]
            stage = "coverage"
            validate_publication(self.task, [reference], self.load_manifest)
            self._validate_assigned_evidence(manifest)
            self.coverage_valid = True
            stage = "freshness"
            if digest in self.rejected_digests:
                raise ValueError("Publication is unchanged from a rejected candidate")
            self.validated_artifacts[reference] = digest
            stage = "acceptance"
            result = self.recorder(status="satisfied", disposition="observation", summary=summary,
                                   evidence_refs=[reference])
            payload = json.loads(result)
            self.acceptance_recorded = bool(payload.get("complete"))
            if not self.acceptance_recorded:
                raise ValueError("Acceptance remains incomplete; inspect unmet frozen requirements")
            return json.dumps({**receipt, "complete": True, "semantic_review": "pending"}, sort_keys=True)
        except (ValueError, TypeError, KeyError, OSError) as error:
            diagnostics = getattr(error, "diagnostics", [])
            self.rejected_digests.update(row["sha256"] for row in diagnostics if row.get("sha256"))
            raise ValueError(json.dumps({
                "stage": stage, "reason": str(error), "diagnostics": diagnostics,
                "submitted_items": items, "unassessed_gaps": unassessed_gaps,
                "remaining_submissions": 2 - self.attempts,
            }, sort_keys=True)) from error

    def _validate_assigned_evidence(self, manifest):
        from modules.tools.memory import PublicationValidationError, _artifact_path_from_ref

        assigned = {(row["item_id"], row["target_id"])
                    for row in self.task.recovery_context["inventory_assignment"]}
        for item in manifest["items"]:
            attributes = item.get("attributes", {})
            identifiers = [item["id"], *attributes.get("source_subject_ids", [])]
            if not any((identifier, item["target_id"]) in assigned for identifier in identifiers):
                raise PublicationValidationError("Submitted item is outside the frozen assignment", [{
                    "item_id": item["id"], "target_id": item["target_id"], "field": "items",
                    "reason": "Retain only assigned subjects and their source-linked usages",
                }])
            references = [*attributes.get("source_artifact_refs", []),
                          *attributes.get("input_binding_evidence", []),
                          *attributes.get("interaction", {}).get("evidence_refs", []),
                          *(entry["source_artifact"] for entry in attributes.get("usage_evidence", []))]
            for reference in references:
                try:
                    _artifact_path_from_ref(reference)
                except (OSError, ValueError) as error:
                    raise PublicationValidationError(str(error), [{
                        "item_id": item["id"], "target_id": item["target_id"],
                        "field": "attributes.evidence", "artifact_ref": reference,
                        "reason": "Evidence must be available in the current operation",
                    }]) from error
        for gap in manifest["unassessed_gaps"]:
            if (gap.get("item_id"), gap.get("target_id")) not in assigned:
                raise PublicationValidationError("Submitted gap is outside the frozen assignment", [{
                    "item_id": gap.get("item_id"), "target_id": gap.get("target_id"),
                    "field": "unassessed_gaps", "reason": "Use exact assigned identifiers",
                }])

    def template(self):
        """Render only assigned source entries; no guessed values or synthetic provenance."""
        assignments = self.task.recovery_context.get("inventory_assignment", [])
        source = self.task.recovery_context.get("inventory_assignment_source", {}).get("reference", "")
        try:
            manifest, _ = self.load_manifest(source)
        except (OSError, ValueError, TypeError, KeyError):
            manifest = {"items": []}
        rows = []
        for assignment in assignments:
            subject, target = assignment["item_id"], assignment["target_id"]
            entries = [deepcopy(item) for item in manifest["items"] if item.get("target_id") == target
                       and (item.get("id") == subject
                            or subject in item.get("attributes", {}).get("source_subject_ids", []))]
            rows.append({"item_id": subject, "target_id": target, "retained_items": entries})
        from modules.handlers.utils import sanitize_toon_value

        return (f"Assigned repair templates[{len(rows)}]{{item_id,target_id,retained_items}}:\n"
                + "\n".join("  " + ",".join(sanitize_toon_value(
                    json.dumps(row[key], sort_keys=True) if key == "retained_items" else row[key]
                ) for key in ("item_id", "target_id", "retained_items")) for row in rows))
