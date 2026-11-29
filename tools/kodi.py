"""Kodi repository formats and bounded upstream reads."""

from functools import cmp_to_key
import gzip
import hashlib
import io
import os
import re
from pathlib import PurePosixPath
from urllib.error import URLError
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import xml.etree.ElementTree as ET
import zipfile


class BuildError(Exception):
    """Invalid input or failed validation."""


ADDON_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*", re.ASCII)
VERSION = re.compile(r"(?:(\d+):)?([a-zA-Z0-9.+_@~]+)(?:-([a-zA-Z0-9.+_@~]+))?", re.ASCII)
METADATA = {"xbmc.addon.metadata", "kodi.addon.metadata"}
REPOSITORY = "xbmc.addon.repository"
XML_LIMIT = 32 << 20
ZIP_LIMIT = 96 << 20


def version_parts(value):
    if not isinstance(value, str) or len(value) > 255:
        raise BuildError(f"Invalid Kodi version {value!r}")
    match = VERSION.fullmatch(value)
    if not match:
        raise BuildError(f"Invalid Kodi version {value!r}")
    epoch, upstream, revision = match.groups()
    return int(epoch or 0), upstream.lower(), (revision or "").lower()


def kodi_version(value):
    epoch, upstream, revision = version_parts(value)
    return (f"{epoch}:" if epoch else "") + upstream + (f"-{revision}" if revision else "")


def compare_component(left, right):
    # Kodi compares digit runs numerically, ordinary characters by ASCII order,
    # and a tilde before any other character or the end of a component.
    def order(char):
        return -1 if char == "~" else 0 if not char or char.isdigit() else ord(char)

    digits = re.compile(r"(?:\+?[0-9]+)?")
    a = b = 0
    while a < len(left) and b < len(right):
        while a < len(left) and b < len(right):
            x, y = order(left[a]), order(right[b])
            if x != y:
                return (x > y) - (x < y)
            if x == 0:
                break
            a += 1
            b += 1
        first, second = digits.match(left, a), digits.match(right, b)
        x, y = int(first.group() or 0), int(second.group() or 0)
        if x != y:
            return (x > y) - (x < y)
        a, b = first.end(), second.end()
    x, y = order(left[a:a + 1]), order(right[b:b + 1])
    if a < len(left) and x == 0:
        return 1
    if b < len(right) and y == 0:
        return -1
    return (x > y) - (x < y)


def compare_versions(left, right):
    epoch_a, upstream_a, revision_a = version_parts(left)
    epoch_b, upstream_b, revision_b = version_parts(right)
    return ((epoch_a > epoch_b) - (epoch_a < epoch_b)
            or compare_component(upstream_a, upstream_b)
            or compare_component(revision_a, revision_b))


version_key = cmp_to_key(compare_versions)


def https_url(url, *, directory=False):
    if not isinstance(url, str) or any(char.isspace() for char in url):
        raise BuildError(f"Expected an HTTPS URL, got {url!r}")
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise BuildError(f"Invalid URL {url!r}") from exc
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.fragment or "|" in url or "\\" in url
            or (directory and (not parsed.path.endswith("/") or parsed.query))):
        raise BuildError(f"Invalid HTTPS {'directory' if directory else 'URL'} {url!r}")
    return url


def zip_relative(path):
    if not isinstance(path, str):
        raise BuildError("ZIP path must be a string")
    parts = path.split("/")
    decoded = [unquote(part) for part in parts]
    if (not path.endswith(".zip") or any(not part or part in {".", ".."} for part in decoded)
            or any(not re.fullmatch(r"[A-Za-z0-9.+_~@%-]+", part) for part in parts)
            or any(any(char in part for char in "/\\?#:|") or
                   any(char.isspace() or ord(char) < 32 for char in part) for part in decoded)):
        raise BuildError(f"Unsafe relative ZIP path {path!r}")
    return path


def relative_to(url, base):
    if not url.startswith(base):
        raise BuildError(f"ZIP URL {url!r} must be under {base!r}")
    return zip_relative(url[len(base):])


def package_path(addon):
    return zip_relative(f"{addon.get('id')}/{addon.get('id')}-{kodi_version(addon.get('version'))}.zip")


class HTTPSRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        https_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit=XML_LIMIT, *, user_agent="DMNC-AIO-build"):
    https_url(url)
    request = Request(url, headers={"User-Agent": user_agent, "Accept-Encoding": "identity"})
    if urlsplit(url).netloc == "api.github.com":
        token = os.environ.get("DMNC_GITHUB_TOKEN")
        if token:
            request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with build_opener(HTTPSRedirect()).open(request, timeout=25) as response:
            data = response.read(limit + 1)
    except (URLError, OSError) as exc:
        raise BuildError(f"Cannot download {url}: {exc}") from exc
    if len(data) > limit:
        raise BuildError(f"Response exceeds {limit} bytes: {url}")
    return data


def xml_root(data, tag):
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise BuildError(f"Invalid XML: {exc}") from exc
    if root.tag != tag:
        raise BuildError(f"Expected <{tag}>, got <{root.tag}>")
    return root


def xml_bytes(root):
    ET.indent(root, space="  ")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True) + b"\n"


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def zip_addon(data, addon_id, *, archive_root=None):
    root = archive_root or addon_id
    manifest = f"{root}/addon.xml"
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = set()
            members = set(archive.namelist())
            if sum(entry.file_size for entry in archive.infolist()) > 4 * ZIP_LIMIT:
                raise BuildError("Uncompressed ZIP exceeds the size limit")
            for entry in archive.infolist():
                path = PurePosixPath(entry.filename)
                parts = path.parts
                # Some explicitly configured publisher archives include AppleDouble metadata.
                appledouble = archive_root and (
                    parts == ("__MACOSX", f"._{root}") or
                    len(parts) == 3 and parts[:2] == ("__MACOSX", root)
                    and parts[2].startswith("._") and parts[2][2:] not in {"", ".", ".."}
                    and f"{root}/{parts[2][2:]}" in members
                )
                if (entry.filename in names or (parts[:1] != (root,) and not appledouble)
                        or path.is_absolute() or ".." in path.parts or "\\" in entry.filename):
                    raise BuildError(f"Unexpected ZIP member {entry.filename!r} for {addon_id}")
                names.add(entry.filename)
            if archive.getinfo(manifest).file_size > 1 << 20:
                raise BuildError(f"Oversized {manifest}")
            addon = xml_root(archive.read(manifest), "addon")
            damaged = archive.testzip()
            if damaged:
                raise BuildError(f"Damaged ZIP member {damaged!r}")
    except (zipfile.BadZipFile, KeyError, NotImplementedError, OSError, RuntimeError) as exc:
        raise BuildError(f"Cannot read {manifest} in upstream ZIP: {exc}") from exc
    if addon.get("id") != addon_id or not addon.get("name"):
        raise BuildError(f"Unexpected add-on identity in {manifest}")
    version_parts(addon.get("version", ""))
    return addon


def catalog_path(addon):
    for extension in addon.findall("extension"):
        if extension.get("point") in METADATA:
            path = extension.findtext("path")
            if path:
                return zip_relative(path)
    return package_path(addon)


def set_catalog_path(addon, path):
    if path == catalog_path(addon):
        return
    for extension in addon.findall("extension"):
        if extension.get("point") in METADATA:
            node = extension.find("path")
            if node is None:
                node = ET.SubElement(extension, "path")
            node.text = path
            return
    ET.SubElement(ET.SubElement(addon, "extension", point="xbmc.addon.metadata"), "path").text = path


def check_type(addon, point):
    points = [extension.get("point") for extension in addon.findall("extension")
              if extension.get("point") not in METADATA]
    allowed = {point}
    if point == "xbmc.python.pluginsource":
        # The explicitly approved Netflix add-on ships its own playback service.
        allowed.add("xbmc.service")
    if (point not in points or not set(points) <= allowed or len(set(points)) != len(points)):
        raise BuildError(f"Unexpected functional extensions for {addon.get('id')}: {points}")
    if point == "xbmc.python.pluginsource":
        if addon.findtext("extension[@point='xbmc.python.pluginsource']/provides") != "video":
            raise BuildError("The explicit add-on exception must be a video add-on")


def verify_checksum(data, checksum, algorithm):
    try:
        expected = checksum.decode("ascii").split()[0].lower()
        actual = hashlib.new(algorithm, data, usedforsecurity=algorithm != "md5").hexdigest()
    except (UnicodeError, IndexError, ValueError) as exc:
        raise BuildError(f"Invalid {algorithm} checksum") from exc
    if expected != actual:
        raise BuildError(f"{algorithm} checksum mismatch")


def read_catalog(url, fetch_bytes, checksum_url=None, algorithm=None):
    checksum = fetch_bytes(checksum_url, 8192) if checksum_url else None
    if checksum is not None and not checksum.strip():
        raise BuildError(f"Empty catalog checksum: {checksum_url}")
    data = fetch_bytes(url, XML_LIMIT)
    if algorithm and checksum is not None:
        verify_checksum(data, checksum, algorithm)
    if urlsplit(url).path.endswith(".gz") or data.startswith(b"\x1f\x8b"):
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
                data = stream.read(XML_LIMIT + 1)
        except (OSError, EOFError) as exc:
            raise BuildError(f"Invalid gzip catalog {url}") from exc
        if len(data) > XML_LIMIT:
            raise BuildError(f"Decompressed catalog exceeds limit: {url}")
    return xml_root(data, "addons")


def in_range(version, minimum=None, maximum=None):
    return ((minimum is None or compare_versions(version, minimum) >= 0)
            and (maximum is None or compare_versions(version, maximum) <= 0))


def verify_base_compatibility(addon, kodi):
    interfaces = {"xbmc.addon": ("12.0", kodi), "xbmc.python": ("3.0.0", "3.0.1")}
    for dependency in addon.findall("requires/import"):
        if dependency.get("optional", "false") == "true":
            continue
        dep_id = dependency.get("addon")
        if dep_id not in interfaces:
            continue
        abi, available = interfaces[dep_id]
        required = dependency.get("version") or "0.0.0"
        minimum = dependency.get("minversion") or "0.0.0"
        if kodi_version(minimum) == "0.0.0":
            minimum = required
        if compare_versions(required, abi) < 0 or compare_versions(minimum, available) > 0:
            raise BuildError(f"{addon.get('id')} requires {dep_id} {required} (minversion {minimum}); "
                             f"Kodi supports ABI {abi} to {available}")


def check_native_repository(addon, kodi, fetch_bytes):
    extension = addon.find(f"extension[@point='{REPOSITORY}']")
    dirs = extension.findall("dir")
    active = [
        item for item in dirs
        if in_range(kodi, item.get("minversion") or None, item.get("maxversion") or None)
    ]
    if not active:
        raise BuildError(f"No native repository directory selected for Kodi API {kodi}")
    own_id = addon.get("id")
    results = []
    for item in active:
        info = item.findtext("info")
        checksum = item.find("checksum")
        base = item.findtext("datadir")
        if not info or checksum is None or not checksum.text or not base:
            raise BuildError("Native repository directory is missing info, checksum or datadir")
        https_url(base)
        catalog = read_catalog(info, fetch_bytes, checksum.text, checksum.get("verify"))
        own_packages = [entry for entry in catalog.findall("addon") if entry.get("id") == own_id]
        results.append((info, own_packages))
    return results


def addon_zip(addon_id, manifest):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        file = zipfile.ZipInfo(f"{addon_id}/addon.xml", date_time=(1980, 1, 1, 0, 0, 0))
        file.create_system = 3
        file.external_attr = 0o100644 << 16
        archive.writestr(file, manifest)
    return buffer.getvalue()
