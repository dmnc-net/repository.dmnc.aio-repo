"""Serve three synthetic distribution snapshots to an isolated Kodi instance."""

import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote
import xml.etree.ElementTree as ET

from tools import build, kodi


def repository(addon_id, version, native):
    root = ET.Element("addon", id=addon_id, name=addon_id, version=version, **{"provider-name": "Test"})
    extension = ET.SubElement(root, "extension", point=kodi.REPOSITORY)
    item = ET.SubElement(extension, "dir")
    ET.SubElement(item, "info").text = f"{native}addons.xml"
    ET.SubElement(item, "checksum", verify="sha256").text = f"{native}addons.xml.sha256"
    ET.SubElement(item, "datadir").text = native
    return root


def fixtures(directory, base, live_upstreams=False):
    original_manifest = build.manifest
    original_https_url = kodi.https_url
    responses = {}
    upstream_responses = {}
    entries = []
    first_id = "repository.dmnc.fixture-one"
    second_id = "repository.dmnc.fixture-two"
    for addon_id in (first_id, second_id):
        root = f"{base}{addon_id}/"
        native = f"{root}native/"
        installer = repository(addon_id, "1.0.0", native)
        url = f"{root}stable%2Boriginal.zip"
        responses[url] = kodi.addon_zip(addon_id, kodi.xml_bytes(installer))
        data = base if live_upstreams else root
        entries.append(build.Entry(addon_id, "repository", True, root, {"type": "zip", "url": url},
                                   build.Route(data, "21.0.0")))

    def fetch_bytes(url, limit, **kwargs):
        if live_upstreams and not url.startswith(base):
            key = (url, limit, kwargs.get("user_agent"))
            if key not in upstream_responses:
                upstream_responses[key] = kodi.fetch(url, limit, **kwargs)
            return upstream_responses[key]
        if url not in responses or len(responses[url]) > limit:
            raise kodi.BuildError(f"Missing fixture response: {url}")
        return responses[url]

    def fixture_url(url, **kwargs):
        if live_upstreams and not url.startswith(base):
            return original_https_url(url, **kwargs)
        if not url.startswith(base) or (kwargs.get("directory") and not url.endswith("/")):
            raise kodi.BuildError(f"Invalid loopback fixture URL: {url}")
        return url

    with patch.object(build, "manifest", partial(original_manifest, base_url=base)), \
            patch.object(build, "https_url", fixture_url), patch.object(kodi, "https_url", fixture_url):
        bootstrap_package = build.bootstrap_zip()
        previous = None
        if live_upstreams:
            config = Path("repositories.json")
            live = build.config_entries(build.parse_json(config.read_bytes(), config))
            selections = (live, live + entries[:1], live + entries[1:])
        else:
            selections = (entries[:1], entries, entries[1:])
        for stage, selection in enumerate(selections, start=1):
            for addon_id in (first_id, second_id):
                native = f"{base}{addon_id}/native/"
                update_stage = 3 if live_upstreams else 2
                version = "1.0.1" if stage >= update_stage and addon_id == first_id else "1.0.0"
                addon = repository(addon_id, version, native)
                index = build.catalog([addon])
                responses[native + "addons.xml"] = index
                responses[native + "addons.xml.sha256"] = (kodi.sha256(index) + "\n").encode()
                responses[native + kodi.package_path(addon)] = kodi.addon_zip(addon_id, kodi.xml_bytes(addon))
            snapshot = build.build(selection, previous=previous, fetch_bytes=fetch_bytes)
            snapshot[Path(build.BOOTSTRAP_NAME)] = bootstrap_package
            snapshot.update({Path(unquote(url.removeprefix(base))): data for url, data in responses.items()})
            previous = directory / f"stage-{stage}"
            build.write_snapshot(previous, snapshot)
    (directory / "stage").write_text("1\n", encoding="ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--port", type=int, default=18081)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--live-upstreams", action="store_true")
    args = parser.parse_args()
    base = f"http://127.0.0.1:{args.port}/"
    fixtures(args.directory, base, args.live_upstreams)
    if args.prepare_only:
        return

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *arguments, **kwargs):
            stage = (args.directory / "stage").read_text(encoding="ascii").strip()
            if stage not in {"1", "2", "3"}:
                raise ValueError("Stage must be between 1 and 3")
            super().__init__(*arguments, directory=args.directory / f"stage-{stage}", **kwargs)

    print(f"Bootstrap fixture: {args.directory / 'stage-1' / build.BOOTSTRAP_NAME}", flush=True)
    print(f"Serving fixture snapshots at {base}", flush=True)
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
