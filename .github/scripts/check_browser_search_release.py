#!/usr/bin/env python3
"""Check the public production KB contract before publishing browser search."""

import json
import re
import sys
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

ORIGIN = "https://developer.arm.com"
ENDPOINT = "https://knowledge.armdevtechapi.com/search"
CONFIG = Path(__file__).resolve().parents[2] / "config.browser.production.toml"
MAX_BODY = 1024 * 1024


class RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("KB redirects are not allowed")


def has_tag(value, expected):
    tags = [value] if isinstance(value, str) else value
    return (isinstance(tags, list) and all(isinstance(tag, str) for tag in tags)
            and any(tag in expected for tag in tags))


def check(config=CONFIG):
    with config.open("rb") as source:
        params = tomllib.load(source).get("params", {})
    if not isinstance(params, dict):
        raise ValueError("Invalid production search configuration")
    if params.get("conversational_search_enabled") is False:
        return "Browser-search preflight skipped: search is disabled."
    if (params.get("conversational_search_enabled") is not True
            or params.get("conversational_search_transport") != "browser"
            or params.get("conversational_search_endpoint") != ENDPOINT):
        raise ValueError("Enabled production search must use browser transport and the production KB")
    query = urllib.parse.urlencode({
        "q": "nginx", "doc_type": "Ecosystem Dashboard", "platform": "linux", "k": 1,
    })
    request = urllib.request.Request(
        ENDPOINT + "?" + query, headers={"Origin": ORIGIN, "Accept": "application/json"},
        method="GET",
    )
    with urllib.request.build_opener(RejectRedirect()).open(request, timeout=15) as response:
        if response.status != 200:
            raise ValueError("KB did not return HTTP 200")
        if response.headers.get("Access-Control-Allow-Origin") not in {ORIGIN, "*"}:
            raise ValueError("KB CORS does not allow https://developer.arm.com")
        body = response.read(MAX_BODY + 1)
    if len(body) > MAX_BODY:
        raise ValueError("KB response exceeds 1 MiB")
    data = json.loads(body)
    hits = data.get("results") if isinstance(data, dict) else None
    if not isinstance(hits, list) or len(hits) != 1:
        raise ValueError("KB must return one result for the scoped k=1 probe")
    hit = hits[0]
    if (not isinstance(hit, dict)
            or not has_tag(hit.get("doc_type"), {"Ecosystem Dashboard", "compatibility"})
            or not has_tag(hit.get("platform"), {"linux"})
            or ("edition" in hit and hit["edition"] not in ("open-source", "commercial"))):
        raise ValueError("KB result has invalid dashboard scope or edition")
    url = hit.get("url")
    if not isinstance(url, str) or not re.fullmatch(
        r"https://developer\.arm\.com/ecosystem-dashboard/linux/?\?package=[a-z0-9][a-z0-9._~-]*", url,
    ):
        raise ValueError("KB result does not have a canonical Linux package URL")
    return "Browser-search preflight passed: production KB allows the dashboard origin."


def main():
    try:
        print(check())
    except (OSError, ValueError, TypeError) as error:
        print(f"Browser-search preflight failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
