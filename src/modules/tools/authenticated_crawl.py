"""Bounded authenticated Katana execution shared by discovery entry points."""

import json
import os
import re
import shlex
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import requests

from modules.utils.proxy import resolve_request_proxies


def crawl(material: dict, url: str, inputs: dict, journal=None, authentication: dict | None = None) -> dict:
    """Run Katana with private headers and an exact URL boundary."""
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
        raise ValueError("Katana cannot propagate authentication query parameters")
    allowed = {"depth", "max_items", "duration", "output_file", "seed"}
    if set(inputs) - allowed:
        raise ValueError("Unknown authenticated crawl option")
    limits = {name: inputs.get(name, default) for name, default in
              (("depth", 2), ("max_items", 500), ("duration", 120))}
    if any(type(value) is not int or value < 1 for value in limits.values()):
        raise ValueError("Crawl limits must be positive integers")
    if inputs.get("seed", url) != url:
        raise ValueError("Crawl seed cannot override the authenticated URL")
    boundary = target.rstrip("/")
    scope = "^" + re.escape(boundary) + r"(?:[/?#]|$)"
    with tempfile.TemporaryDirectory(prefix="authenticated-crawl-") as directory:
        path = os.path.join(directory, "headers")
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
            stream.write("\n".join(f"{key}: {value}" for key, value in material["headers"].items()))
        command = ["katana", "-u", url, "-H", path, "-cs", scope, "-dr", "-jc", "-silent", "-jsonl",
                   "-d", str(limits["depth"]), "-mdp", str(limits["max_items"]),
                   "-ct", f"{limits['duration']}s"]
        proxies = resolve_request_proxies() or {}
        proxy = proxies.get(urlsplit(url).scheme)
        if proxy:
            command.extend(["-proxy", proxy])
        result = subprocess.run(command, capture_output=True, text=True, timeout=limits["duration"] + 15,
                                check=True)
    output_file = inputs.get("output_file")
    if journal is not None and not output_file:
        Path("artifacts").mkdir(exist_ok=True)
        output_file = str(Path("artifacts") / f"authenticated-crawl-{uuid.uuid4().hex}.jsonl")
    if output_file:
        Path(output_file).parent.mkdir(parents=True, exist_ok=True)
        with open(output_file, "w", encoding="utf-8") as stream:
            stream.write(result.stdout)
    if journal is not None:
        journal.append(tool_use_id=uuid.uuid4().hex, tool_name="shell", success=True, correctable=False,
                       tool_input={"command": shlex.join(command), "url": url},
                       output={"artifact_ref": f"artifact:{Path(output_file).resolve()}"},
                       invocation_context={"authentication": [{**authentication, "input": {
                           "command": shlex.join(command), "url": url,
                       }}]} if authentication else None)
    return {"format": "katana_jsonl", "output": result.stdout, "seed": url, "limits": limits}


def run_adapter(material_file: str, url: str, inputs: dict) -> dict:
    """Resolve the adapter-owned file without exposing its contents in tool arguments."""
    with open(material_file, encoding="utf-8") as stream:
        return crawl(json.load(stream), url, inputs)
