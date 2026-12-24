"""Discover source-defined navigation and native form request usages from saved HTML."""

from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from modules.tools.http_request_usages import (
    attach_usage,
    is_sensitive_parameter_name,
    literal,
    mask_sensitive_parameters,
    masked_sensitive_value,
    request_usage,
    symbolic,
)


class _HTMLUsages(HTMLParser):
    def __init__(self, page_url: str):
        super().__init__(convert_charrefs=True)
        self.page_url = page_url
        self.usages = []
        self.form = None
        self.gaps = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href") and not attrs["href"].startswith(("#", "javascript:", "mailto:")):
            usage = request_usage("GET", urljoin(self.page_url, attrs["href"]))
            mask_sensitive_parameters(usage["parameters"])
            self.usages.append(usage)
        if tag == "form":
            if "onsubmit" in attrs:
                # Gaps do not need parameters; retain only the path so a
                # secret-bearing action query cannot leak into the manifest.
                action = attrs.get("action")
                if action:
                    action = urlsplit(str(action)).path
                self.gaps.append({"reason": "script_controlled_form", "action": action})
                self.form = None
            else:
                self.form = {
                    "url": urljoin(self.page_url, attrs.get("action") or self.page_url),
                    "method": attrs.get("method", "GET").upper(),
                    "inputs": [],
                    "encoding": attrs.get("enctype", "application/x-www-form-urlencoded"),
                }
        if self.form is not None and tag in {"input", "textarea", "select"} and attrs.get("name"):
            if "disabled" in attrs or attrs.get("type", "text") in {"submit", "button", "reset", "image"}:
                return
            sensitive = is_sensitive_parameter_name(attrs["name"]) or (
                tag == "input" and attrs.get("type", "").lower() == "password"
            )
            if sensitive:
                value = masked_sensitive_value()
            elif tag == "input" and attrs.get("type") != "file" and "value" in attrs:
                value = literal(attrs["value"])
            else:
                value = symbolic(attrs["name"])
            entry = {"name": attrs["name"], "location": "query", "value": value,
                     "required": "required" in attrs}
            if tag == "input" and attrs.get("type", "text").lower() == "file":
                entry["part_type"] = "file"
            self.form["inputs"].append(entry)

    def handle_endtag(self, tag):
        if tag != "form" or self.form is None:
            return
        form, self.form = self.form, None
        if form["method"] not in {"GET", "POST"}:
            self.gaps.append({"reason": "unsupported_form_method", "method": form["method"]})
            return
        if form["method"] == "GET":
            usage = request_usage("GET", form["url"], parameters=form["inputs"])
            mask_sensitive_parameters(usage["parameters"])
        else:
            usage = request_usage(
                "POST",
                form["url"],
                body={
                    "state": "structured",
                    "encoding": form["encoding"],
                    "fields": [{**entry, "location": "body"} for entry in form["inputs"]],
                },
            )
            # request_usage parses the action URL query into parameters, as
            # for GET forms; mask sensitive values the same way.
            mask_sensitive_parameters(usage["parameters"])
        self.usages.append(usage)


def html_inventory(
    text: str, *, page_url: str, target: str, target_id: str, source_ref: str,
    discovery_context: dict | None = None, subject_ref: str = "",
) -> dict:
    """Preserve native form/link combinations without executing scripts or submitting forms."""
    parser = _HTMLUsages(page_url)
    parser.feed(text[:4_000_000])
    manifest = {"schema_version": 1, "items": [], "unassessed_gaps": parser.gaps}
    for usage in parser.usages:
        evidence = {"kind": "html_source", "source_artifact": source_ref, "page_url": page_url}
        if isinstance(discovery_context, dict):
            evidence["discovery_context"] = discovery_context
        if subject_ref:
            evidence["subject_ref"] = subject_ref
        attach_usage(
            manifest,
            usage,
            target=target,
            target_id=target_id,
            evidence=evidence,
        )
    return manifest
