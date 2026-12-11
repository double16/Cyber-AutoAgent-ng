"""Discover source-defined navigation and native form request usages from saved HTML."""

from html.parser import HTMLParser
from urllib.parse import urljoin

from modules.tools.http_request_usages import attach_usage, literal, request_usage, symbolic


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
            self.usages.append(request_usage("GET", urljoin(self.page_url, attrs["href"])))
        if tag == "form":
            if "onsubmit" in attrs:
                self.gaps.append({"reason": "script_controlled_form", "action": attrs.get("action")})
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
            value = (
                literal(attrs["value"])
                if tag == "input" and attrs.get("type") != "file" and "value" in attrs
                else symbolic(attrs["name"])
            )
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
        self.usages.append(usage)


def html_inventory(text: str, *, page_url: str, target: str, target_id: str, source_ref: str) -> dict:
    """Preserve native form/link combinations without executing scripts or submitting forms."""
    parser = _HTMLUsages(page_url)
    parser.feed(text[:4_000_000])
    manifest = {"schema_version": 1, "items": [], "unassessed_gaps": parser.gaps}
    for usage in parser.usages:
        attach_usage(
            manifest,
            usage,
            target=target,
            target_id=target_id,
            evidence={"kind": "html_source", "source_artifact": source_ref, "page_url": page_url},
        )
    return manifest
