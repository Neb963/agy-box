#!/usr/bin/env python3
"""Capture public P0 evidence on a disposable runner, not a production parser."""
from __future__ import annotations

import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import ssl
import sys
from datetime import datetime, timezone
from urllib.request import HTTPRedirectHandler, HTTPSHandler, ProxyHandler, Request, build_opener

LIMIT = 5 * 1024 * 1024
ENDPOINTS = {
    "relays": "https://api.mullvad.net/public/relays/wireguard/v2/",
    "connection": "https://am.i.mullvad.net/json",
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("Public capture refuses redirects")


def deadline(signum, frame):
    raise TimeoutError("Public capture exceeded ten seconds")


def fetch(url: str) -> tuple[bytes, object]:
    opener = build_opener(ProxyHandler({}), NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "agy-box-P0-public-probe"})
    previous = signal.signal(signal.SIGALRM, deadline)
    signal.alarm(10)
    try:
        with opener.open(request, timeout=10) as response:
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                raise ValueError("Expected HTTP 200 application/json")
            raw = response.read(LIMIT + 1)
        if len(raw) > LIMIT:
            raise ValueError("Public payload exceeds five MiB")
        value = json.loads(raw)
        if not isinstance(value, (dict, list)) or not value:
            raise ValueError("Expected a nonempty JSON container")
        return raw, value
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def sanitize(value: object, key: str = "") -> object:
    """Retain check shape/booleans, never retain runner identity or location."""
    if isinstance(value, dict):
        return {k: sanitize(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize(v) for v in value]
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, str):
        if key == "ip":
            family = ipaddress.ip_address(value).version
            return "192.0.2.1" if family == 4 else "2001:db8::1"
        if key == "mullvad_exit_ip_hostname" and re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,252}", value):
            return value
        return "<redacted>"
    if isinstance(value, int):
        return 0
    if isinstance(value, float):
        return 0.0
    raise ValueError("Unexpected JSON type")


def sample(value: object, depth: int = 0) -> object:
    if depth > 6:
        return "<depth-limit>"
    if isinstance(value, list):
        return {"count": len(value), "first": [sample(v, depth + 1) for v in value[:2]]}
    if isinstance(value, dict):
        return {k: sample(v, depth + 1) for k, v in value.items()}
    return value


def main() -> int:
    if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("RUNNER_OS") != "Linux":
        print("Public capture is restricted to disposable Linux GitHub Actions runners.", file=sys.stderr)
        return 2
    os.umask(0o077)
    output = Path("p0-public-evidence")
    output.mkdir(exist_ok=False)
    failures = 0
    for name, url in ENDPOINTS.items():
        record = {"url": url, "utc": datetime.now(timezone.utc).isoformat(), "commit": os.environ.get("GITHUB_SHA")}
        try:
            raw, value = fetch(url)
            record.update(status="captured", raw_bytes=len(raw), raw_sha256=hashlib.sha256(raw).hexdigest())
            if name == "connection":
                value = sanitize(value)
                record["redaction"] = "IP replaced by documentation address; other strings/numbers redacted except exit hostname; shape, nulls and booleans retained."
                raw = (json.dumps(value, indent=2, ensure_ascii=True) + "\n").encode()
            (output / (name + ".json")).write_bytes(raw)
            record["stored_sha256"] = hashlib.sha256(raw).hexdigest()
            print(name + " sample: " + json.dumps(sample(value), ensure_ascii=True)[:16000], flush=True)
        except Exception as exc:
            failures += 1
            record.update(status="blocked", error_type=type(exc).__name__)
        (output / (name + "-provenance.json")).write_text(json.dumps(record, indent=2) + "\n")
        print(json.dumps(record, ensure_ascii=True), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
