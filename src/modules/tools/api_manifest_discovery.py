"""Scoped API contract acquisition through anonymous or validated opaque HTTP contexts."""

import asyncio
import hashlib
import json
import re
from urllib.parse import urljoin, urlsplit

from strands import tool

from modules.tools.api_contract_inventory import (
    contract_inventory,
    external_references,
    parse_api_document,
    parse_schema_document,
)
from modules.tools.artifact_lineage import (
    API_ACQUISITION,
    AUTHENTICATED_ACQUISITION,
    INVENTORY_CONVERSION,
    json_artifact_digest,
    lineage_to_payload,
    make_lineage_link,
)
from modules.tools.client_bundle_inventory import _write_json_artifact
from modules.tools.http_request import http_request
from modules.tools.mapping_http_retry import mapping_get_with_retry
from modules.tools.recon_inventory_manifest import (
    _canonical_url,
    _in_scope,
    resolve_inventory_target,
    write_inventory_manifest,
)

_MANIFEST_PATHS = (
    "/openapi.json",
    "/swagger.json",
    "/swagger-json",
    "/api-docs",
    "/v3/api-docs",
    "/openapi.yaml",
    "/swagger.yaml",
)


def manifest_candidates(target: str, endpoints: list[str], references: list[str]) -> list[str]:
    """Discover conventional locations only for an explicitly assigned API surface."""
    parsed = urlsplit(target)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    result = [urljoin(origin, path) for path in _MANIFEST_PATHS]
    for endpoint in endpoints:
        path = urlsplit(endpoint).path
        match = re.match(r"(/(?:api(?:/v\d+)?|v\d+))(?:/|$)", path, re.IGNORECASE)
        if match:
            result.extend(origin + match[1] + "/" + name for name in ("openapi.json", "swagger.json"))
    return list(dict.fromkeys([*(urljoin(target, ref) for ref in references), *result]))


def mapping_auth_context(credential_id: str) -> dict:
    """Bind acquisition to the active task. Required authentication never falls back to anonymous."""
    from modules.tools.memory import _active_finding_source_task, _get_database_store, _operation_id

    task = _active_finding_source_task(_get_database_store(), _operation_id())
    if task is None:
        raise ValueError("API discovery requires an active task")
    context = task.auth_context or {}
    requirement = task.recovery_context.get("authentication_requirement", {})
    required = context.get("mode") == "authenticated" or (
        requirement.get("required", False)
        or bool(requirement.get("roles"))
        or requirement.get("comparison", "none") != "none"
    )
    ids = context.get("credential_ids", [])
    if not credential_id and len(ids) == 1:
        credential_id = ids[0]
    if required and not credential_id:
        raise ValueError("Authenticated mapping coverage gap: no unambiguous validated context")
    if credential_id and credential_id not in ids:
        raise ValueError("Mapping credential is not bound to the active task")
    return {
        "mode": "authenticated" if credential_id else "anonymous",
        "credential_id": credential_id,
        "task_uid": task.task_uid,
        "roles": requirement.get("roles", []),
    }


@tool
async def api_manifest_inventory(
    output_file: str,
    target: str = "",
    target_id: str = "target-1",
    endpoints: list[str] | None = None,
    references: list[str] | None = None,
    credential_id: str = "",
) -> str:
    """Fetch authoritative API contracts for an assigned API-like surface and publish request usages.

    Call when paths indicate an API, JSON API responses were observed, or documentation is linked.
    Supply discovered Swagger UI/spec references. Authentication uses a task-bound opaque credential ID;
    failed authenticated acquisition never retries anonymously. Artifacts contain no authentication material.
    """
    target, target_id = resolve_inventory_target(target or target_id, target_id)
    if not _canonical_url(target):
        raise ValueError("API mapping requires a registered HTTP target")
    context = mapping_auth_context(credential_id)
    candidates = manifest_candidates(target, endpoints or [], references or [])
    captures, documents, queue, visited = [], {}, list(candidates), set()
    reference_urls = set()
    acquisition_role = AUTHENTICATED_ACQUISITION if context["mode"] == "authenticated" else API_ACQUISITION
    lineage = []

    async def fetch(url):
        if context["mode"] == "authenticated":
            from modules.tools.authentication import authenticated_http_request

            return json.loads(
                await asyncio.to_thread(
                    authenticated_http_request, "GET", url, context["credential_id"], allow_redirects=False
                )
            )
        return await http_request("GET", url)

    while queue and len(visited) < 32:
        url = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        if not _in_scope(url, target):
            captures.append({"url": url, "outcome": "out_of_scope"})
            continue
        try:
            response = await mapping_get_with_retry(lambda: fetch(url))
            status = response.get("status_code", response.get("status"))
            body = response.get("body", "")
            capture = {
                "url": url,
                "status": status,
                "discovery_context": context,
                "acquisition_attempts": response["acquisition_attempts"],
            }
            captures.append(capture)
            if status != 200:
                capture["outcome"] = "denied" if status in {401, 403} else "unavailable"
                continue
            try:
                document = parse_schema_document(body) if url in reference_urls else parse_api_document(body)
            except ValueError as error:
                capture.update(outcome="not_supported_contract", reason=str(error))
                # Swagger UI uses explicit url/configUrl declarations; no arbitrary link crawling.
                queue.extend(
                    urljoin(url, ref)
                    for ref in re.findall(r"""(?:configUrl|url)[\"\']?\s*:\s*["']([^"']+)["']""", body[:4_000_000])
                )
                continue
            capture["outcome"] = "reference_document" if url in reference_urls else "contract"
            document_key = hashlib.sha256((url + json.dumps(context, sort_keys=True)).encode()).hexdigest()
            document_ref = _write_json_artifact(f"artifacts/api_contracts/{document_key}.json", document)
            capture["artifact_ref"] = document_ref
            if link := make_lineage_link(
                output_ref=document_ref,
                producer_role=acquisition_role,
                output_digest=json_artifact_digest(document),
                subject=url,
            ):
                lineage.append(link)
            documents[url] = document
            refs = [urljoin(url, ref) for ref in external_references(document)]
            reference_urls.update(refs)
            queue.extend(refs)
        except Exception as error:
            # No exception message: a transport may embed secret query/header values.
            captures.append(
                {
                    "url": url,
                    "outcome": "acquisition_failed",
                    "error_type": type(error).__name__,
                    "discovery_context": context,
                }
            )
    from modules.tools.recon_inventory_manifest import _merge_inventory_manifests, records_to_inventory_manifest

    sources = []
    for capture in captures:
        if capture.get("outcome") != "contract":
            continue
        try:
            manifest = contract_inventory(
                json.dumps(documents[capture["url"]]),
                document_url=capture["url"],
                target=target,
                target_id=target_id,
                source_ref=capture["artifact_ref"],
                discovery_context=context,
                documents=documents,
            )
        except (ValueError, TypeError, AttributeError, KeyError):
            capture.update(outcome="malformed_contract", reason="Invalid operation declarations")
            continue
        if manifest["items"]:
            sources.append((capture["artifact_ref"], manifest))
    if sources:
        manifest = _merge_inventory_manifests(sources)
    else:
        manifest = records_to_inventory_manifest([{"url": target}], target=target, target_id=target_id)
        manifest["items"] = [item for item in manifest["items"] if item["kind"] == "service"]
        for item in manifest["items"]:
            item["attributes"]["interaction"]["operations"] = []
    manifest.setdefault("unassessed_gaps", []).extend(
        {"reason": "api_manifest_acquisition", **capture}
        for capture in captures
        if capture.get("outcome") not in {"contract", "reference_document"}
    )
    if queue:
        manifest["unassessed_gaps"].append({"reason": "api_manifest_discovery_limit", "remaining": len(queue)})
    manifest["mapping_coverage"] = [
        {
            "workstream": "api_contracts",
            "discovery_context": context,
            "attempts": captures,
            "contracts": sum(capture.get("outcome") == "contract" for capture in captures),
        }
    ]
    from modules.operation_plugins.web.review_facts import acquisition_summary

    summary = acquisition_summary(manifest)
    manifest["acquisition_summary"] = summary
    result = write_inventory_manifest(output_file, manifest)
    result["acquisition_summary"] = summary
    for source_ref, _source_manifest in sources:
        if link := make_lineage_link(
            input_ref=source_ref,
            output_ref=result["artifact_ref"],
            producer_role=INVENTORY_CONVERSION,
            output_digest=result.get("sha256"),
            subject=target,
        ):
            lineage.append(link)
    result["artifact_lineage"] = lineage_to_payload(lineage)
    return json.dumps(result)


@tool
async def mapping_fetch_artifact(url: str, output_file: str, credential_id: str = "") -> str:
    """Capture an in-scope HTML/JavaScript source through the task's selected HTTP context.

    Persist source and a hash-bound acquisition-context sidecar. Static parsers need only these artifacts.
    HTTP contexts do not establish browser-session authentication. Redirects are not followed.
    """
    from modules.tools.client_bundle_inventory import _write_binary_artifact

    target, _ = resolve_inventory_target("")
    if not _canonical_url(target):
        raise ValueError("Source mapping requires a registered HTTP target")
    if not _in_scope(url, target):
        raise ValueError("Mapping source is outside the assigned target")
    context = mapping_auth_context(credential_id)

    async def fetch():
        if context["mode"] == "authenticated":
            from modules.tools.authentication import authenticated_http_request

            return json.loads(
                await asyncio.to_thread(
                    authenticated_http_request, "GET", url, context["credential_id"], allow_redirects=False
                )
            )
        else:
            return await http_request("GET", url)

    response = await mapping_get_with_retry(fetch)
    status = response.get("status_code", response.get("status"))
    if status != 200:
        raise ValueError(f"Mapping source acquisition failed with HTTP {status}")
    body = response.get("body", "").encode()
    if len(body) > 16_000_000:
        raise ValueError("Mapping source exceeds analysis limit")
    source_ref = _write_binary_artifact(output_file, body)
    context_ref = _write_json_artifact(
        output_file + ".context.json",
        {
            "source_artifact": source_ref,
            "url": url,
            "sha256": hashlib.sha256(body).hexdigest(),
            "discovery_context": context,
            "acquisition_attempts": response["acquisition_attempts"],
        },
    )
    role = AUTHENTICATED_ACQUISITION if context["mode"] == "authenticated" else API_ACQUISITION
    lineage = [
        link
        for link in (
            make_lineage_link(
                output_ref=source_ref,
                producer_role=role,
                output_digest=hashlib.sha256(body).hexdigest(),
                subject=url,
            ),
            make_lineage_link(
                input_ref=source_ref,
                output_ref=context_ref,
                producer_role=role,
                input_digest=hashlib.sha256(body).hexdigest(),
                subject=url,
            ),
        )
        if link is not None
    ]
    return json.dumps(
        {
            "artifact_ref": source_ref,
            "context_ref": context_ref,
            "status": status,
            "artifact_lineage": lineage_to_payload(lineage),
        }
    )
