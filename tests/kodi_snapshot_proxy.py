"""Serve staged AIO files at their production URLs for the test profile."""

import os
from pathlib import Path
from urllib.parse import urlsplit

from mitmproxy import http


SNAPSHOTS = Path(os.environ["DMNC_KODI_SNAPSHOTS"])
DISTRIBUTION = os.environ["DMNC_KODI_DISTRIBUTION"]


def request(flow: http.HTTPFlow):
    url = flow.request.pretty_url
    if not url.startswith(DISTRIBUTION):
        return
    relative = urlsplit(url[len(DISTRIBUTION):]).path
    if not relative or any(part in {"", ".", ".."} for part in relative.split("/")):
        flow.response = http.Response.make(404)
        return
    # Read the active snapshot once per request. The driver replaces this marker atomically.
    stage = (SNAPSHOTS / "stage").read_text(encoding="ascii").strip()
    file = SNAPSHOTS / f"stage-{stage}" / relative
    if flow.request.method not in {"GET", "HEAD"} or not file.is_file():
        flow.response = http.Response.make(404)
        return
    data = file.read_bytes()
    headers = {"Content-Type": "application/octet-stream"}
    flow.response = http.Response.make(200, data if flow.request.method == "GET" else b"", headers)
    if flow.request.method == "HEAD":
        flow.response.headers["Content-Length"] = str(len(data))
