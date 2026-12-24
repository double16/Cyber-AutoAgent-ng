"""Session-bound inventory conversion from browser HAR and rendered-HTML artifacts.

The pure core wraps the existing deterministic converters
(:func:`http_capture_inventory` and :func:`html_inventory`) and merges their
manifests with :func:`_merge_inventory_manifests`. It performs no I/O. The
``@tool`` wrapper resolves current-operation artifacts, binds every input to
the active task's frozen interactive-discovery subject and credentials, writes
one validated manifest, and returns a summary only -- never manifest or HAR
text. Acceptance is through ``inventory_conversion`` lineage from the
consumed sources, never through the tool's ``analyze`` capability alone.
"""

import hashlib
import json
from collections import Counter
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse, urlunparse

from strands import tool

from modules.tools.artifact import resolve_operation_artifact_path
from modules.tools.artifact_lineage import (
    INVENTORY_CONVERSION,
    file_digest,
    lineage_to_payload,
    make_lineage_link,
)
from modules.tools.html_request_inventory import html_inventory
from modules.tools.http_capture_inventory import http_capture_inventory
from modules.tools.memory import canonical_artifact_reference
from modules.tools.recon_inventory_manifest import (
    _canonical_url,
    _merge_inventory_manifests,
    resolve_inventory_target,
    write_inventory_manifest,
)

DENIAL_STATUSES = frozenset({401, 403})
_CONTROL_TAGS = frozenset({"form", "input", "textarea", "select", "button"})


def bound_discovery_context(*, subject_ref: str, credential_ids, browser_identity_generation=None) -> dict:
    """Return the bound discovery context stamped into every converter input."""

    return {
        "mode": "authenticated",
        "credential_ids": [str(item) for item in credential_ids or ()],
        "subject_ref": subject_ref,
        "browser_identity_generation": browser_identity_generation,
    }


def _active_interactive_task():
    """Return the sole active task, or ``None`` when no workflow executor owns the call."""

    try:
        from modules.tools.memory import _active_finding_source_task, _get_database_store, _operation_id

        return _active_finding_source_task(_get_database_store(), _operation_id())
    except Exception:
        return None


def _bound_context(*, subject_ref: str = "", target_id: str = "target-1", target: str = "", credential_ids=None):
    """Fix subject, target ID, credentials, and identity generation from the active task.

    Caller-supplied subject, credential, target-ID, and target values are all
    overridden: the binding is controller-owned, not model-authored. The
    target is resolved solely from the task's first target ID through the
    registered-target boundary, falling back only to the origin of the
    task-bound discovery URL. An active task without a target ID is rejected
    rather than falling back to a caller-supplied value. Requires an
    ``interactive_discovery`` recovery context.
    """

    task = _active_interactive_task()
    if task is None:
        raise ValueError("inventory_from_browser_observations requires a sole active task")
    recovery = getattr(task, "recovery_context", None) or {}
    discovery = recovery.get("interactive_discovery") if isinstance(recovery, dict) else None
    if not isinstance(discovery, dict) or not str(discovery.get("url") or "").strip():
        raise ValueError("inventory_from_browser_observations requires an interactive_discovery context")
    subject = str(discovery["url"]).strip()
    auth_context = getattr(task, "auth_context", None) or {}
    credentials = (
        [str(item) for item in auth_context.get("credential_ids", ())] if isinstance(auth_context, dict) else []
    )
    task_target_ids = [str(item).strip() for item in (getattr(task, "target_ids", None) or []) if str(item).strip()]
    if not task_target_ids:
        raise ValueError("inventory_from_browser_observations requires a bound target_id on the active task")
    bound_target_id = task_target_ids[0]
    resolved_target, _resolved_id = resolve_inventory_target(bound_target_id, bound_target_id)
    if not _is_http_url(resolved_target) and _is_http_url(subject):
        parsed_subject = urlparse(subject)
        resolved_target = urlunparse((parsed_subject.scheme, parsed_subject.netloc, "", "", "", ""))
    try:
        from modules.tools.browser import browser_identity_generation

        generation = browser_identity_generation()
    except Exception:
        generation = None
    return subject, bound_target_id, resolved_target, credentials, generation


def _normalize_source(source, kind: str, index: int) -> tuple[str, str]:
    """Normalize one ``(source_ref, text)`` source, mapping, or bare text."""

    if isinstance(source, (tuple, list)) and len(source) == 2:
        return str(source[0]), str(source[1])
    if isinstance(source, dict):
        reference = (
            source.get("source_ref") or source.get("source_artifact") or source.get("artifact_ref") or source.get("ref")
        )
        text = source.get("text", source.get("content", ""))
        if reference and isinstance(text, str):
            return str(reference), text
    if isinstance(source, str):
        return f"artifact:{kind}_{index}", source
    raise ValueError(f"{kind} source {index} must be a (source_ref, text) pair")


def _is_http_url(value: str) -> bool:
    parsed = urlparse(str(value or ""))
    return parsed.scheme.lower() in {"http", "https"} and bool(parsed.hostname)


class _PageInfoParser(HTMLParser):
    """Extract the base/canonical URL and whether the page exposes controls."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.base_href = ""
        self.canonical_href = ""
        self.has_controls = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "base" and not self.base_href and attrs.get("href"):
            self.base_href = attrs["href"]
        elif tag == "link" and not self.canonical_href:
            rel = str(attrs.get("rel") or "").lower().split()
            if "canonical" in rel and attrs.get("href"):
                self.canonical_href = attrs["href"]
        if tag in _CONTROL_TAGS or (
            tag == "a" and attrs.get("href") and not attrs["href"].startswith(("#", "javascript:", "mailto:"))
        ):
            self.has_controls = True


def _inspect_html(text: str) -> tuple[str, str, bool]:
    parser = _PageInfoParser()
    parser.feed(text)
    return parser.base_href, parser.canonical_href, parser.has_controls


def _denial_candidates(manifest: dict, subject_ref: str) -> list[dict]:
    """Collect 401/403 usage evidence for the subject from one HAR manifest."""

    subject = _canonical_url(subject_ref)
    if not subject:
        return []
    candidates = []
    for item in manifest.get("items", []):
        if not isinstance(item, dict):
            continue
        attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
        usage = attributes.get("request_usage") if isinstance(attributes.get("request_usage"), dict) else {}
        if _canonical_url(usage.get("url") or item.get("value") or "") != subject:
            continue
        for evidence in attributes.get("usage_evidence", []) or []:
            if (
                isinstance(evidence, dict)
                and evidence.get("response_status") in DENIAL_STATUSES
                and evidence.get("source_artifact")
            ):
                candidates.append({"status": evidence["response_status"], "source_ref": evidence["source_artifact"]})
    return candidates


def _annotate_denial_candidates(
    manifest: dict, candidates: list[dict], html_infos: list[dict], subject_ref: str
) -> None:
    """Annotate denial candidates only; the controller re-verifies structured denial claims."""

    subject = _canonical_url(subject_ref)
    paired = next(
        (info for info in html_infos if not info["has_controls"] and _canonical_url(info["page_url"]) == subject),
        None,
    )
    if paired is None or not candidates:
        return
    for candidate in candidates:
        for item in manifest.get("items", []):
            if not isinstance(item, dict):
                continue
            attributes = item.get("attributes") if isinstance(item.get("attributes"), dict) else {}
            usage = attributes.get("request_usage") if isinstance(attributes.get("request_usage"), dict) else {}
            if _canonical_url(usage.get("url") or item.get("value") or "") != subject:
                continue
            if not any(
                isinstance(evidence, dict)
                and evidence.get("source_artifact") == candidate["source_ref"]
                and evidence.get("response_status") == candidate["status"]
                for evidence in attributes.get("usage_evidence", []) or []
            ):
                continue
            attributes.setdefault(
                "denial_candidate",
                {
                    "status": candidate["status"],
                    "subject_ref": subject_ref,
                    "source_ref": candidate["source_ref"],
                    "html_source_ref": paired["source_ref"],
                    "accessible_controls_remaining": False,
                    "control_free": True,
                    "requires_controller_reverification": True,
                },
            )


def build_browser_observation_inventory(
    har_sources=(),
    html_sources=(),
    *,
    target: str,
    target_id: str = "target-1",
    subject_ref: str = "",
    credential_ids=(),
    browser_identity_generation=None,
    discovery_context: dict | None = None,
) -> dict:
    """Merge HAR (observed) and HTML (inferred) usages under one bound discovery context.

    Sources that fail to parse, produce no items, or (for HTML) have no
    derivable page URL are skipped with a source-identifying gap; one good
    source is enough. An empty aggregate raises instead of returning a
    manifest that downstream writers would reject or misread.
    """

    context = (
        dict(discovery_context)
        if isinstance(discovery_context, dict)
        else bound_discovery_context(
            subject_ref=subject_ref,
            credential_ids=credential_ids,
            browser_identity_generation=browser_identity_generation,
        )
    )
    sources: list[tuple[str, dict]] = []
    gaps: list[dict] = []
    html_infos: list[dict] = []
    denial_candidates: list[dict] = []
    for index, raw_source in enumerate(har_sources or ()):
        source_ref, text = _normalize_source(raw_source, "har", index)
        try:
            manifest = http_capture_inventory(
                text,
                target=target,
                target_id=target_id,
                source_ref=source_ref,
                discovery_context=context,
                subject_ref=subject_ref,
            )
        except (ValueError, TypeError, KeyError, AttributeError, json.JSONDecodeError) as error:
            gaps.append(
                {
                    "reason": "browser_observation_source_skipped",
                    "source_kind": "har",
                    "source_ref": source_ref,
                    "error_type": type(error).__name__,
                }
            )
            continue
        if not manifest.get("items"):
            gaps.append({"reason": "empty_browser_observation_source", "source_kind": "har", "source_ref": source_ref})
            continue
        denial_candidates.extend(_denial_candidates(manifest, subject_ref))
        sources.append((source_ref, manifest))
    for index, raw_source in enumerate(html_sources or ()):
        source_ref, text = _normalize_source(raw_source, "html", index)
        base_href, canonical_href, has_controls = _inspect_html(text)
        page_url = ""
        for candidate in (base_href, canonical_href):
            if candidate and _is_http_url(candidate):
                page_url = candidate
                break
            if candidate and _is_http_url(subject_ref):
                page_url = urljoin(subject_ref, candidate)
                break
        if not page_url and _is_http_url(subject_ref):
            page_url = subject_ref
        html_infos.append({"source_ref": source_ref, "page_url": page_url, "has_controls": has_controls})
        if not page_url:
            gaps.append({"reason": "page_url_unknown", "source_kind": "html", "source_ref": source_ref})
            continue
        try:
            manifest = html_inventory(
                text,
                page_url=page_url,
                target=target,
                target_id=target_id,
                source_ref=source_ref,
                discovery_context=context,
                subject_ref=subject_ref,
            )
        except (ValueError, TypeError, KeyError, AttributeError) as error:
            gaps.append(
                {
                    "reason": "browser_observation_source_skipped",
                    "source_kind": "html",
                    "source_ref": source_ref,
                    "error_type": type(error).__name__,
                }
            )
            continue
        if not manifest.get("items"):
            gaps.append({"reason": "empty_browser_observation_source", "source_kind": "html", "source_ref": source_ref})
            continue
        sources.append((source_ref, manifest))
    if not sources:
        raise ValueError("browser observation inventory produced no in-scope inventory items from supplied sources")
    merged = _merge_inventory_manifests(sources)
    merged.setdefault("unassessed_gaps", []).extend(gaps)
    _annotate_denial_candidates(merged, denial_candidates, html_infos, subject_ref)
    if not merged.get("items"):
        raise ValueError("browser observation inventory produced no in-scope inventory items from supplied sources")
    return merged


browser_observation_inventory = build_browser_observation_inventory
inventory_from_browser_observations_core = build_browser_observation_inventory


def _as_list(value) -> list:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


@tool(
    inputSchema={
        "json": {
            "type": "object",
            "properties": {
                "har_artifacts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Current-operation HAR or HTTP-capture artifact references.",
                },
                "html_artifacts": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Current-operation rendered HTML artifact references.",
                },
                "output_file": {
                    "type": "string",
                    "description": "Path for the validated inventory manifest.",
                },
                "subject_ref": {
                    "type": "string",
                    "description": "Bound from the active task's interactive_discovery URL; supplied values are overridden.",
                },
                "target_id": {
                    "type": "string",
                    "description": "Bound from the active task's first target ID; supplied values are overridden.",
                },
                "target": {
                    "type": "string",
                    "description": "Bound from the active task's first target ID and registered target value; "
                    "supplied values are overridden.",
                },
                "credential_ids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Bound from the active task's auth_context; supplied values are overridden.",
                },
            },
            "required": ["output_file"],
        }
    }
)
def inventory_from_browser_observations(
    har_artifacts: list[str] | None = None,
    html_artifacts: list[str] | None = None,
    output_file: str = "",
    subject_ref: str = "",
    target_id: str = "target-1",
    target: str = "",
    credential_ids: list[str] | None = None,
) -> str:
    """Convert browser HAR and rendered HTML artifacts into one bound inventory manifest.

    Binding is fixed from the active task: the frozen interactive-discovery
    URL is the subject, credentials come from the task auth context, and the
    target and target ID come from the task's first registered target.
    Supplied target, target ID, subject, and credential values are overridden.
    This tool performs no browser
    execution and is not charged against interactive limits; it converts
    retained artifacts only and returns a summary with artifact lineage.
    """

    har_list = _as_list(har_artifacts)
    html_list = _as_list(html_artifacts)
    if not har_list and not html_list:
        raise ValueError("inventory_from_browser_observations requires at least one har_artifact or html_artifact")
    bound_subject, bound_target_id, bound_target, bound_credentials, generation = _bound_context(
        subject_ref=subject_ref, target_id=target_id, target=target, credential_ids=credential_ids
    )
    consumed: list[tuple[str, str, str, str]] = []
    skipped: list[dict] = []
    for kind, values in (("har", har_list), ("html", html_list)):
        for supplied in dict.fromkeys(str(value) for value in values if str(value).strip()):
            try:
                path = resolve_operation_artifact_path(supplied)
                with open(path, "rb") as source:
                    raw = source.read()
                digest = file_digest(path) or hashlib.sha256(raw).hexdigest()
                reference = canonical_artifact_reference(path)
            except (OSError, TypeError, ValueError) as error:
                skipped.append({"source_artifact": supplied, "source_kind": kind, "error_type": type(error).__name__})
                continue
            consumed.append((reference, raw.decode("utf-8", errors="replace"), digest, kind))
    if not consumed:
        raise ValueError("inventory_from_browser_observations could not read any supplied source artifact")
    manifest = build_browser_observation_inventory(
        [(reference, text) for reference, text, _digest, kind in consumed if kind == "har"],
        [(reference, text) for reference, text, _digest, kind in consumed if kind == "html"],
        target=bound_target,
        target_id=bound_target_id,
        subject_ref=bound_subject,
        credential_ids=bound_credentials,
        browser_identity_generation=generation,
    )
    if not manifest.get("items"):
        raise ValueError("browser observation inventory produced no in-scope inventory items")
    result = write_inventory_manifest(output_file, manifest)
    used_refs = {
        reference
        for item in manifest.get("items", [])
        if isinstance(item, dict)
        for reference in (
            item.get("attributes", {}).get("source_artifact_refs", [])
            if isinstance(item.get("attributes"), dict)
            else []
        )
        if isinstance(reference, str)
    }
    lineage = []
    for reference, _text, digest, _kind in consumed:
        if reference not in used_refs:
            continue
        link = make_lineage_link(
            input_ref=reference,
            output_ref=str(result.get("artifact_ref") or ""),
            producer_role=INVENTORY_CONVERSION,
            input_digest=digest,
            output_digest=result.get("sha256"),
            subject=bound_subject,
        )
        if link is not None:
            lineage.append(link)
    per_source_counts = {}
    for reference, _text, _digest, _kind in consumed:
        if reference in used_refs:
            per_source_counts[reference] = sum(
                1
                for item in manifest.get("items", [])
                if isinstance(item, dict)
                and isinstance(item.get("attributes"), dict)
                and reference in item["attributes"].get("source_artifact_refs", [])
            )
    provenance_counts: Counter[str] = Counter()
    for item in manifest.get("items", []):
        interaction = item.get("attributes", {}).get("interaction", {}) if isinstance(item, dict) else {}
        if isinstance(interaction, dict) and isinstance(interaction.get("operation_provenance_by_operation"), dict):
            provenance_counts.update(interaction["operation_provenance_by_operation"].values())
        elif isinstance(interaction, dict):
            provenance_counts[interaction.get("operation_provenance", "unknown")] += 1
    gap_reason_counts: Counter[str] = Counter(
        gap["reason"] if isinstance(gap, dict) and gap.get("reason") else "unassessed"
        for gap in manifest.get("unassessed_gaps", [])
    )
    return json.dumps(
        {
            "artifact_ref": result.get("artifact_ref"),
            "sha256": result.get("sha256"),
            "item_count": result.get("item_count", len(manifest.get("items", []))),
            "per_source_counts": per_source_counts,
            "provenance_counts": dict(sorted(provenance_counts.items())),
            "gap_reason_counts": dict(sorted(gap_reason_counts.items())),
            "artifact_lineage": lineage_to_payload(lineage),
            "subject_ref": bound_subject,
            "target_id": bound_target_id,
            "credential_ids": bound_credentials,
            "skipped_sources": skipped,
        },
        sort_keys=True,
    )
