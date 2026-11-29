"""Build and validate the DMNC repository distribution snapshot."""

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
from functools import partial
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET

from tools.kodi import (
    ADDON_ID, BuildError, REPOSITORY, XML_LIMIT, ZIP_LIMIT, addon_zip, catalog_path, check_type,
    check_native_repository, compare_versions, fetch, https_url, in_range, read_catalog,
    relative_to, set_catalog_path, sha256, verify_base_compatibility, version_key, version_parts,
    xml_bytes, zip_addon,
)


AIO_ID = "repository.dmnc.aio-repo"
NAME = "DMNC All-in-One Repository"
BOOTSTRAP_VERSION = "0.0.1"
INITIAL_VERSION = "1.0.0"
BOOTSTRAP_NAME = f"{AIO_ID}.zip"
DISTRIBUTION_URL = f"https://raw.githubusercontent.com/dmnc-net/{AIO_ID}/distribution/"
MIN_KODI_API = "21.0.0"
KODI_CLIENT_VERSIONS = {"21.0.0": "21.0", "21.3.0": "21.3", "21.90.902": "22.0"}
NETFLIX_ID = "plugin.video.netflix"
NETFLIX_BASE = "https://github.com/lekma/plugin.video.netflix/releases/download/"
NETFLIX_LATEST = "https://api.github.com/repos/lekma/plugin.video.netflix/releases/latest"
STABLE_VERSION = re.compile(r"[1-9][0-9]*\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class Route:
    data: str
    min_kodi: str
    max_kodi: str | None = None

    @property
    def slug(self):
        return sha256(json_bytes(asdict(self)))


@dataclass(frozen=True)
class Entry:
    addon_id: str
    kind: str
    enabled: bool
    official: str
    source: dict
    route: Route


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()


def parse_json(data, label):
    def unique_object(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise BuildError(f"Duplicate key {key!r} in {label}")
            obj[key] = value
        return obj

    try:
        return json.loads(data, object_pairs_hook=unique_object)
    except (ValueError, UnicodeError) as exc:
        raise BuildError(f"Invalid JSON in {label}: {exc}") from exc


def keys(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() <= set(required) | set(optional):
        raise BuildError(f"Expected fields {', '.join(required)} with optional {', '.join(optional) or 'none'}")


def route_from_json(value):
    keys(value, ("data", "min_kodi"), ("max_kodi",))
    data, minimum, maximum = value["data"], value["min_kodi"], value.get("max_kodi")
    https_url(data, directory=True)
    if not isinstance(minimum, str) or (maximum is not None and not isinstance(maximum, str)):
        raise BuildError("Compatibility versions must be strings")
    if not in_range(minimum, MIN_KODI_API, maximum):
        raise BuildError("Invalid Kodi compatibility range")
    return Route(data, minimum, maximum)


def config_entries(value):
    keys(value, ("schema", "entries"))
    if type(value["schema"]) is not int or value["schema"] != 1 or not isinstance(value["entries"], list):
        raise BuildError("Expected schema 1 and an entries list")
    seen = {AIO_ID}
    entries = []
    for item in value["entries"]:
        keys(item, ("id", "kind", "enabled", "official", "source", "route"))
        addon_id, kind, enabled, official, source, raw_route = (
            item[field] for field in ("id", "kind", "enabled", "official", "source", "route")
        )
        if not isinstance(addon_id, str) or not ADDON_ID.fullmatch(addon_id) or addon_id in seen:
            raise BuildError(f"Invalid or duplicate add-on ID {addon_id!r}")
        seen.add(addon_id)
        if kind not in ("repository", "direct-addon") or type(enabled) is not bool:
            raise BuildError(f"Invalid kind or enabled flag for {addon_id}")
        https_url(official)
        route = route_from_json(raw_route)
        if not isinstance(source, dict):
            raise BuildError(f"Invalid source for {addon_id}")
        source_type = source.get("type")
        if source_type == "zip":
            keys(source, ("type", "url"), ("archive_root",))
            https_url(source["url"])
            relative_to(source["url"], route.data)
            if "archive_root" in source and (
                    not isinstance(source["archive_root"], str) or not ADDON_ID.fullmatch(source["archive_root"])):
                raise BuildError(f"Invalid ZIP root for {addon_id}")
        elif source_type == "catalog":
            keys(source, ("type", "url", "data"), ("checksum", "verify"))
            https_url(source["url"])
            https_url(source["data"], directory=True)
            if "checksum" in source:
                https_url(source["checksum"])
            if "verify" in source and (not "checksum" in source or source["verify"] not in ("md5", "sha256")):
                raise BuildError(f"Invalid catalog verification method for {addon_id}")
        elif source_type == "github-release":
            keys(source, ("type", "url"))
            https_url(source["url"])
            if urlsplit(source["url"]).hostname != "api.github.com":
                raise BuildError("GitHub release metadata must come from api.github.com")
        else:
            raise BuildError(f"Unknown source type {source_type!r} for {addon_id}")
        if kind == "direct-addon" and (addon_id != NETFLIX_ID or route.data != NETFLIX_BASE
                                       or source_type != "github-release" or source["url"] != NETFLIX_LATEST):
            raise BuildError("Only the lekma Netflix release channel is an approved direct add-on")
        if addon_id == NETFLIX_ID and kind != "direct-addon":
            raise BuildError("Netflix must be declared as a direct-addon exception")
        entries.append(Entry(addon_id, kind, enabled, official, source, route))
    return sorted(entries, key=lambda entry: entry.addon_id)


def release_url(entry, fetch_bytes):
    release = parse_json(fetch_bytes(entry.source["url"], XML_LIMIT), entry.source["url"])
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        raise BuildError("GitHub did not return a stable, published release")
    if not isinstance(release.get("assets"), list):
        raise BuildError("GitHub release has no asset list")
    assets = []
    for asset in release["assets"]:
        if not isinstance(asset, dict):
            raise BuildError("Invalid GitHub release asset")
        name, url = asset.get("name"), asset.get("browser_download_url")
        if isinstance(name, str) and name.startswith(f"{entry.addon_id}-") and name.endswith(".zip"):
            relative = relative_to(https_url(url), entry.route.data)
            if unquote(relative.rsplit("/", 1)[-1]) != name:
                raise BuildError(f"Unexpected release asset URL for {name}")
            assets.append((url.replace("+", "%2B"), asset.get("digest")))
    if len(assets) != 1:
        raise BuildError(f"Expected one original ZIP asset, found {len(assets)}")
    return assets[0]


def package_url(entry, fetch_bytes):
    source = entry.source
    if source["type"] == "zip":
        return source["url"], None, None
    if source["type"] == "github-release":
        url, digest = release_url(entry, fetch_bytes)
        return url, None, digest
    root = read_catalog(source["url"], fetch_bytes, source.get("checksum"), source.get("verify"))
    matches = [addon for addon in root.findall("addon") if addon.get("id") == entry.addon_id]
    if not matches:
        raise BuildError("Selected add-on not found in upstream catalog")
    point = REPOSITORY if entry.kind == "repository" else "xbmc.python.pluginsource"
    for addon in matches:
        check_type(addon, point)
        version_parts(addon.get("version", ""))
    addon = max(matches, key=lambda candidate: version_key(candidate.get("version")))
    return source["data"] + catalog_path(addon), addon, None


def resolve_entry(entry, fetch_bytes):
    url, indexed, expected_digest = package_url(entry, fetch_bytes)
    path = relative_to(url, entry.route.data)
    package = fetch_bytes(url, ZIP_LIMIT)
    digest = sha256(package)
    if expected_digest and expected_digest != f"sha256:{digest}":
        raise BuildError(f"GitHub release asset digest mismatch: {url}")
    addon = zip_addon(package, entry.addon_id, archive_root=entry.source.get("archive_root"))
    point = REPOSITORY if entry.kind == "repository" else "xbmc.python.pluginsource"
    check_type(addon, point)
    version = addon.get("version")
    if indexed is not None and compare_versions(indexed.get("version"), version) != 0:
        raise BuildError(f"Catalog version {indexed.get('version')} does not match ZIP version {version}")
    native_feeds = {}
    native_catalog_cache = {}

    def native_fetch(url, limit, *, user_agent):
        key = (url, user_agent)
        if key not in native_catalog_cache:
            native_catalog_cache[key] = fetch_bytes(url, limit, user_agent=user_agent)
        return native_catalog_cache[key]

    for kodi in sorted({entry.route.min_kodi, *KODI_CLIENT_VERSIONS}, key=version_key):
        if in_range(kodi, entry.route.min_kodi, entry.route.max_kodi):
            verify_base_compatibility(addon, kodi)
            if entry.kind == "repository":
                # Publishers can use Kodi's product version to select a catalog.
                # In particular the Piers product version differs from its prerelease API.
                client_version = KODI_CLIENT_VERSIONS.get(kodi) or ".".join(version_parts(kodi)[1].split(".")[:2])
                reader = partial(native_fetch, user_agent=f"Kodi/{client_version}")
                for info, own_packages in check_native_repository(addon, kodi, reader):
                    native_feeds[info] = sorted(set(item.get("version", "") for item in own_packages),
                                                key=version_key)
    set_catalog_path(addon, path)
    return addon, {"version": version, "url": url, "sha256": digest, "native_feeds": native_feeds}


def manifest(version, routes=(), base_url=DISTRIBUTION_URL):
    root = ET.Element("addon", id=AIO_ID, name=NAME, version=version, **{"provider-name": "DMNC"})
    requires = ET.SubElement(root, "requires")
    ET.SubElement(requires, "import", addon="xbmc.addon", version=MIN_KODI_API)
    repository = ET.SubElement(root, "extension", point=REPOSITORY)
    for location, route in [("self", Route(f"{base_url}packages/", MIN_KODI_API)),
                            *((f"upstream/{route.slug}", route) for route in routes)]:
        attrs = {"minversion": route.min_kodi}
        if route.max_kodi:
            attrs["maxversion"] = route.max_kodi
        directory = ET.SubElement(repository, "dir", attrs)
        ET.SubElement(directory, "info").text = f"{base_url}{location}/addons.xml"
        ET.SubElement(directory, "checksum", verify="sha256").text = f"{base_url}{location}/addons.xml.sha256"
        ET.SubElement(directory, "datadir").text = route.data
        # AIO owns the self packages and can guarantee their hash sidecars.
        if location == "self":
            ET.SubElement(directory, "hashes").text = "sha256"
    if version != BOOTSTRAP_VERSION:
        metadata = ET.SubElement(root, "extension", point="xbmc.addon.metadata")
        ET.SubElement(metadata, "summary", lang="en_GB").text = NAME
        ET.SubElement(metadata, "description", lang="en_GB").text = "A curated selection of Kodi repositories."
        ET.SubElement(metadata, "platform").text = "all"
    return root


def bootstrap_zip():
    return addon_zip(AIO_ID, xml_bytes(manifest(BOOTSTRAP_VERSION)))


def catalog(addons):
    root = ET.Element("addons")
    root.extend(sorted(addons, key=lambda addon: addon.get("id")))
    return xml_bytes(root)


def write_catalog(files, location, addons):
    path = Path(location, "addons.xml")
    data = files[path] = catalog(addons)
    files[Path(f"{path}.sha256")] = (sha256(data) + "\n").encode()


def package_file(version):
    return Path("packages", AIO_ID, f"{AIO_ID}-{version}.zip")


def checked_state(previous):
    empty = {"version": None, "manifest": None, "routes": [], "packages": {}, "upstreams": {}}
    if previous is None:
        return empty, {}
    path = previous / "state.json"
    try:
        state = parse_json(path.read_bytes(), path)
    except OSError as exc:
        raise BuildError(f"Cannot read previous distribution state {path}: {exc}") from exc
    keys(state, ("version", "manifest", "routes", "packages", "upstreams"))
    if (not isinstance(state["version"], str) or not STABLE_VERSION.fullmatch(state["version"])
            or not isinstance(state["manifest"], str) or not SHA256.fullmatch(state["manifest"])
            or not isinstance(state["routes"], list) or not isinstance(state["packages"], dict)
            or not isinstance(state["upstreams"], dict) or state["version"] not in state["packages"]):
        raise BuildError("Invalid previous distribution state")
    for addon_id, upstream in state["upstreams"].items():
        if not ADDON_ID.fullmatch(addon_id) or not isinstance(upstream, dict) or not isinstance(upstream.get("version"), str):
            raise BuildError("Invalid previous upstream state")
        version_parts(upstream["version"])
    for route in state["routes"]:
        route_from_json(route)
    files = {}
    for version, digest in state["packages"].items():
        if (not STABLE_VERSION.fullmatch(version) or not isinstance(digest, str) or not SHA256.fullmatch(digest)
                or compare_versions(version, state["version"]) > 0):
            raise BuildError(f"Invalid historical AIO package record {version}")
        path = package_file(version)
        try:
            package = (previous / path).read_bytes()
        except OSError as exc:
            raise BuildError(f"Missing historical AIO package {path}: {exc}") from exc
        if sha256(package) != digest or zip_addon(package, AIO_ID).get("version") != version:
            raise BuildError(f"Invalid historical AIO package {path}")
        files[path] = package
    return state, files


def build(entries, previous=None, fetch_bytes=fetch):
    state, files = checked_state(previous)
    routes = {route_from_json(raw) for raw in state["routes"]}
    feeds = defaultdict(list)
    upstreams = {}
    errors = []
    for entry in entries:
        if not entry.enabled:
            continue
        try:
            addon, info = resolve_entry(entry, fetch_bytes)
            old = state["upstreams"].get(entry.addon_id)
            if old and compare_versions(info["version"], old["version"]) < 0:
                raise BuildError(f"Upstream version decreased from {old['version']} to {info['version']}")
        except BuildError as exc:
            errors.append(f"{entry.addon_id}: {exc}")
            continue
        routes.add(entry.route)
        feeds[entry.route].append(addon)
        upstreams[entry.addon_id] = info
    if errors:
        raise BuildError("Upstream validation failed. The published snapshot was retained.\n" + "\n".join(errors))
    routes = sorted(routes, key=lambda route: route.slug)
    fingerprint = sha256(xml_bytes(manifest(INITIAL_VERSION, routes)))
    version = state["version"] or INITIAL_VERSION
    if state["manifest"] is not None and state["manifest"] != fingerprint:
        major, minor, patch = map(int, version.split("."))
        version = f"{major}.{minor}.{patch + 1}"
    current = manifest(version, routes)
    package = addon_zip(AIO_ID, xml_bytes(current))
    path = package_file(version)
    if path in files and files[path] != package:
        raise BuildError(f"AIO version {version} would overwrite a released package")
    files[path] = package
    packages = {}
    for path, package in list(files.items()):
        digest = sha256(package)
        packages[zip_addon(package, AIO_ID).get("version")] = digest
        files[Path(f"{path}.sha256")] = (digest + "\n").encode()
    write_catalog(files, "self", [current])
    for route in routes:
        write_catalog(files, f"upstream/{route.slug}", feeds[route])
    files[Path("state.json")] = json_bytes({
        "version": version, "manifest": fingerprint, "routes": [asdict(route) for route in routes],
        "packages": packages, "upstreams": upstreams,
    })
    return files


def write_snapshot(output, files):
    if output.exists():
        raise BuildError(f"Output must be a new directory: {output}")
    for name, data in sorted(files.items()):
        target = output / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("repositories.json"))
    sub = parser.add_subparsers(dest="command", required=True)
    bootstrap = sub.add_parser("bootstrap", help="Generate or verify the stable bootstrap ZIP")
    bootstrap.add_argument("--check", action="store_true")
    bootstrap.add_argument("--output", type=Path, default=Path(BOOTSTRAP_NAME))
    sub.add_parser("validate", help="Validate the configuration without network access")
    snapshot = sub.add_parser("build", help="Validate upstreams and build an unpublished snapshot")
    snapshot.add_argument("--previous", type=Path)
    snapshot.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "bootstrap":
            expected = bootstrap_zip()
            if args.check:
                if args.output.read_bytes() != expected:
                    raise BuildError(f"Bootstrap ZIP differs from generated package: {args.output}")
            else:
                args.output.write_bytes(expected)
            return 0
        entries = config_entries(parse_json(args.config.read_bytes(), args.config))
        if args.command == "build":
            files = build(entries, args.previous)
            write_snapshot(args.output, files)
            state = parse_json(files[Path("state.json")], "built distribution state")
            print(f"AIO {state['version']}")
            for addon_id, info in state["upstreams"].items():
                print(f"{addon_id} {info['version']} {info['url']}")
        return 0
    except (BuildError, OSError) as exc:
        print(exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
