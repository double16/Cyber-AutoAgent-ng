"""Bounded authenticated crawler execution shared by discovery entry points."""

import hashlib
import json
import os
import re
import shlex
import subprocess
import tempfile
import uuid
from contextlib import nullcontext
from pathlib import Path
from urllib.parse import urlsplit

import requests

from modules.tools.artifact_lineage import AUTHENTICATED_ACQUISITION, make_lineage_link
from modules.utils.proxy import resolve_request_proxies

BUILTIN_CRAWLERS = frozenset({"katana", "feroxbuster", "gospider"})


def crawl(material: dict, url: str, inputs: dict, journal=None, authentication: dict | None = None,
          tool_name: str = "katana") -> dict:
    """Run a supported crawler with private authentication and bounded execution."""
    if tool_name not in BUILTIN_CRAWLERS:
        raise ValueError("Unknown authenticated crawler")
    from modules.tools.authentication import _credential_target_url_contains
    from modules.utils.redaction import register_runtime_secret

    defaults = requests.utils.default_headers()
    for name, value in material.get("headers", {}).items():
        if defaults.get(name) != value:
            register_runtime_secret(value)
    target = material.get("target", url)
    if not _credential_target_url_contains(target, url, label="crawl URL"):
        raise ValueError("Crawl URL is outside the authenticated boundary")
    if material.get("params") or urlsplit(material["url"]).query:
        raise ValueError("Crawler cannot propagate authentication query parameters")
    allowed = {"depth", "max_items", "duration", "output_file", "seed"}
    if tool_name != "katana":
        allowed.remove("max_items")
        if urlsplit(target).path not in {"", "/"}:
            raise ValueError("This crawler requires origin-wide authentication")
    if tool_name == "feroxbuster":
        allowed.add("wordlist")
    if set(inputs) - allowed:
        raise ValueError("Unknown authenticated crawl option")
    limits = {name: inputs.get(name, default) for name, default in
              (("depth", 2), ("max_items", 500), ("duration", 120))}
    if any(type(value) is not int or value < 1 for value in limits.values()):
        raise ValueError("Crawl limits must be positive integers")
    if inputs.get("seed", url) != url:
        raise ValueError("Crawl seed cannot override the authenticated URL")
    if tool_name != "katana":
        limits.pop("max_items")
    boundary = target.rstrip("/")
    scope = "^" + re.escape(boundary) + r"(?:[/?#]|$)"
    with tempfile.TemporaryDirectory(prefix="authenticated-crawl-") as directory:
        path = os.path.join(directory, "headers")
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            stream.write("\n".join(f"{key}: {value}" for key, value in material["headers"].items()))
        proxies = resolve_request_proxies(url=url) or {}
        proxy = proxies.get(urlsplit(url).scheme)
        if tool_name == "katana":
            command = ["katana", "-u", url, "-H", path, "-cs", scope, "-dr", "-jc", "-silent", "-jsonl",
                       "-d", str(limits["depth"]), "-mdp", str(limits["max_items"]),
                       "-ct", f"{limits['duration']}s"]
            gate = nullcontext(proxy)
        else:
            from modules.tools.crawl_proxy import origin_proxy

            parsed = urlsplit(url)
            request_path = parsed.path or "/"
            with open(path, "w", encoding="utf-8") as stream:
                stream.write(f"GET {request_path} HTTP/1.1\r\nHost: {parsed.netloc}\r\n")
                stream.write("".join(f"{key}: {value}\r\n" for key, value in material["headers"].items()
                                     if key.lower() != "host"))
                stream.write("\r\n")
            if tool_name == "feroxbuster":
                wordlist = inputs.get("wordlist")
                if not isinstance(wordlist, str) or not Path(wordlist).is_file():
                    raise ValueError("Feroxbuster requires a local wordlist")
                command = ["feroxbuster", "--request-file", path, "--protocol", parsed.scheme,
                           "--wordlist", str(Path(wordlist).resolve()), "--depth", str(limits["depth"]),
                           "--time-limit", f"{limits['duration']}s", "--silent", "--json", "--no-state"]
            else:
                command = ["gospider", "-s", url, "--burp", path, "--whitelist", scope,
                           "--no-redirect", "--robots=false", "--sitemap=false", "--other-source=false",
                           "--depth", str(limits["depth"]), "--quiet"]
            gate = origin_proxy(target, proxy)
        with gate as selected_proxy:
            if selected_proxy:
                command.extend(["--proxy", selected_proxy])
            result = subprocess.run(command, capture_output=True, text=True, timeout=limits["duration"] + 15,
                                    check=True, stdin=subprocess.DEVNULL)
    output_file = inputs.get("output_file")
    if journal is not None and not output_file:
        Path("artifacts").mkdir(exist_ok=True)
        output_file = str(Path("artifacts") / f"authenticated-crawl-{uuid.uuid4().hex}.jsonl")
    if output_file:
        Path(output_file).parent.mkdir(parents=True, exist_ok=True)
        with open(output_file, "w", encoding="utf-8") as stream:
            stream.write(result.stdout)
    if journal is not None:
        output_ref = f"artifact:{Path(output_file).resolve()}"
        lineage = [
            link
            for link in (
                make_lineage_link(
                    output_ref=output_ref,
                    producer_role=AUTHENTICATED_ACQUISITION,
                    output_digest=hashlib.sha256(result.stdout.encode("utf-8")).hexdigest(),
                    subject=url,
                ),
            )
            if link is not None
        ]
        journal.append(tool_use_id=uuid.uuid4().hex, tool_name="shell", success=True, correctable=False,
                       tool_input={"command": shlex.join(command), "url": url},
                       output={"artifact_ref": output_ref,
                               "sha256": hashlib.sha256(result.stdout.encode("utf-8")).hexdigest()},
                       artifact_lineage=lineage,
                       invocation_context={"authentication": [{**authentication, "input": {
                           "command": shlex.join(command), "url": url,
                       }}]} if authentication else None)
    return {"format": {"katana": "katana_jsonl", "feroxbuster": "feroxbuster",
                       "gospider": "gospider_text"}[tool_name], "output": result.stdout, "seed": url, "limits": limits}


def run_adapter(material_file: str, url: str, inputs: dict, tool_name: str = "katana") -> dict:
    """Resolve the adapter-owned file without exposing its contents in tool arguments."""
    with open(material_file, encoding="utf-8") as stream:
        return crawl(json.load(stream), url, inputs, tool_name=tool_name)
