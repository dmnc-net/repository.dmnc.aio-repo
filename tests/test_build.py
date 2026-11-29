"""Offline tests using synthetic upstream catalogs and original ZIP fixtures."""

from copy import deepcopy
import gzip
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

from tools.build import (
    AIO_ID, BOOTSTRAP_NAME, BOOTSTRAP_VERSION, INITIAL_VERSION, NETFLIX_BASE, NETFLIX_ID,
    NETFLIX_LATEST, bootstrap_zip, build, catalog, config_entries, manifest, package_file,
    parse_json, resolve_entry, write_snapshot,
)
from tools.kodi import (
    BuildError, HTTPSRedirect, REPOSITORY, addon_zip, catalog_path, compare_versions, fetch, sha256, verify_checksum,
    xml_bytes, zip_addon,
)


REPO_ID = "repository.example"
BASE = "https://upstream.example/releases/"
NATIVE = "https://upstream.example/native/"


def repo_manifest(addon_id=REPO_ID, version="2.1.0"):
    return ET.fromstring(f"""
      <addon id="{addon_id}" version="{version}" name="Example repository" provider-name="Example">
        <extension point="{REPOSITORY}">
          <dir minversion="19.0.0" maxversion="20.9.9">
            <info>{NATIVE}old.xml</info>
            <checksum>{NATIVE}old.xml.sha256</checksum>
            <datadir>{NATIVE}</datadir>
          </dir>
          <dir minversion="21.0.0">
            <info>{NATIVE}addons.xml.gz</info>
            <checksum verify="sha256">{NATIVE}addons.xml.gz.sha256</checksum>
            <datadir>{NATIVE}</datadir>
          </dir>
        </extension>
        <extension point="xbmc.addon.metadata">
          <summary lang="en_GB">Example repository</summary>
          <description>Original description</description>
          <license>MIT</license>
        </extension>
      </addon>
    """)


def video_manifest(addon_id=NETFLIX_ID, version="2.0.6"):
    return ET.fromstring(f"""
      <addon id="{addon_id}" version="{version}" name="Example video add-on">
        <requires><import addon="xbmc.python" version="3.0.0"/></requires>
        <extension point="xbmc.python.pluginsource" library="addon.py"><provides>video</provides></extension>
        <extension point="xbmc.service" library="service.py"/>
        <extension point="xbmc.addon.metadata"><license>MIT</license></extension>
      </addon>
    """)


def entry(addon_id=REPO_ID, *, base=BASE, enabled=True, kind="repository", source=None):
    return {
        "id": addon_id, "enabled": enabled, "kind": kind,
        "official": base, "source": source or {"type": "zip", "url": f"{base}{addon_id}.zip"},
        "route": {"data": base, "min_kodi": "21.0.0"},
    }


def config(*entries):
    return {"schema": 1, "entries": list(entries)}


class Upstream:
    def __init__(self):
        self.responses = {}
        self.requests = []
        data = gzip.compress(catalog([video_manifest("plugin.video.other")]), mtime=0)
        self.responses[NATIVE + "addons.xml.gz"] = data
        self.responses[NATIVE + "addons.xml.gz.sha256"] = (sha256(data) + "\n").encode()

    def __call__(self, url, limit, *, user_agent=None):
        self.requests.append(url)
        if url not in self.responses:
            raise BuildError(f"HTTP 404 for {url}")
        return self.responses[url]

    def package(self, item, addon):
        package = addon_zip(item["id"], xml_bytes(addon))
        self.responses[item["source"]["url"]] = package
        return package


class ConfigTests(unittest.TestCase):
    def test_github_credentials_are_scoped_to_the_api(self):
        with patch.dict(os.environ, DMNC_GITHUB_TOKEN="test-token"), patch("tools.kodi.build_opener") as factory:
            opener = factory.return_value
            opener.open.return_value.__enter__.return_value.read.return_value = b"response"
            fetch(NETFLIX_LATEST)
            request = opener.open.call_args.args[0]
            self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
            redirected = HTTPSRedirect().redirect_request(request, None, 302, "Found", {}, BASE)
            self.assertIsNone(redirected.get_header("Authorization"))
            fetch(NETFLIX_BASE)
            self.assertIsNone(opener.open.call_args.args[0].get_header("Authorization"))

    def test_config_validation(self):
        invalid = [
            config(entry(), entry()),
            config(entry(AIO_ID)),
            config(entry("bad/id")),
            config(entry(enabled=1)),
            config(entry(kind="direct-addon")),
            config(entry(NETFLIX_ID)),
            config(entry(NETFLIX_ID, base="https://github.com/atrHusK/plugin.video.netflix/releases/download/",
                         kind="direct-addon", source={"type": "github-release",
                         "url": "https://api.github.com/repos/atrHusK/plugin.video.netflix/releases/latest"})),
            config(entry(base="http://upstream.example/")),
            config(entry(source={"type": "zip", "url": f"{BASE}%2e%2e/unsafe.zip"})),
            config(entry(source={"type": "zip", "url": f"{BASE}nested%2Ffile.zip"})),
            config(entry(source={"type": "zip", "url": f"{BASE}installer.zip", "archive_root": "../repo"})),
            config(entry(source={"type": "zip", "url": "https://another.example/file.zip"})),
            config(dict(entry(), route={"data": BASE, "min_kodi": "21.0.0", "max_kodi": "20.9.0"})),
            config(dict(entry(), typo=True)),
        ]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(BuildError):
                config_entries(value)
        self.assertEqual(config_entries(config(entry()))[0].addon_id, REPO_ID)
        with self.assertRaisesRegex(BuildError, "Duplicate key"):
            parse_json(b'{"schema":1,"schema":1,"entries":[]}', "config")

    def test_version_ordering(self):
        for lower, higher in [
            ("0.0.1", "1.0.0"), ("1.0.0", "1.0.1"), ("1.9", "1.10"),
            ("1.1~rc1", "1.1"), ("1.0~beta2", "1.0~beta10"),
            ("1.0-9", "1.0-10"), ("99.9", "1:1.0"), ("1.0", "1.0+fork"),
            ("1.0-1", "1.0-1a"),
        ]:
            self.assertLess(compare_versions(lower, higher), 0)
            self.assertGreater(compare_versions(higher, lower), 0)
        self.assertEqual(compare_versions("01.0+Fork", "1.0+fork"), 0)
        self.assertEqual(compare_versions("1.", "1.0"), 0)


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.upstream = Upstream()
        self.entry = entry()
        self.original = self.upstream.package(self.entry, repo_manifest())
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)

    def build(self, *entries, previous=None):
        return build(config_entries(config(*entries)), previous=previous, fetch_bytes=self.upstream)

    def save(self, name, files):
        target = self.directory / name
        write_snapshot(target, files)
        return target

    def test_native_feeds_use_the_target_kodi_client_version(self):
        requests = set()

        def negotiated_fetch(url, limit, *, user_agent=None):
            if url.startswith(NATIVE):
                if user_agent is None:
                    raise BuildError("Native feed returned HTTP 404 without a Kodi user agent")
                requests.add((url, user_agent))
            return self.upstream(url, limit)

        build(config_entries(config(self.entry)), fetch_bytes=negotiated_fetch)
        self.assertEqual(requests, {
            (NATIVE + endpoint, agent)
            for endpoint in ("addons.xml.gz", "addons.xml.gz.sha256")
            for agent in ("Kodi/21.0", "Kodi/21.3", "Kodi/22.0")
        })

    @staticmethod
    def read_catalogs(files, prefix):
        return {
            path: ET.fromstring(data).findall("addon")
            for path, data in files.items()
            if path.parts[0] == prefix and path.name == "addons.xml"
        }

    def test_xml_zip_and_hashes_are_reproducible(self):
        first = self.build(self.entry)
        self.assertEqual(first, self.build(self.entry))
        self.assertEqual(first, self.build(self.entry, previous=self.save("first", first)))
        for path, data in first.items():
            if path.suffix in {".xml", ".zip"}:
                verify_checksum(data, first[Path(f"{path}.sha256")], "sha256")
                with self.assertRaises(BuildError):
                    verify_checksum(data + b"X", first[Path(f"{path}.sha256")], "sha256")
        aio = zip_addon(first[package_file(INITIAL_VERSION)], AIO_ID)
        self.assertEqual(tuple(self.read_catalogs(first, "self").values())[0][0].attrib, aio.attrib)
        self.assertEqual(aio.get("version"), INITIAL_VERSION)
        self.assertEqual(len(aio.findall("extension/dir")), 2)
        self.assertEqual(set(p.name for p in first if p.suffix == ".zip"),
                         {f"{AIO_ID}-{INITIAL_VERSION}.zip"})

    def test_bootstrap_has_self_directory_and_single_member(self):
        bootstrap = bootstrap_zip()
        self.assertEqual(bootstrap, Path(BOOTSTRAP_NAME).read_bytes())
        self.assertEqual(bootstrap, bootstrap_zip())
        with zipfile.ZipFile(io.BytesIO(bootstrap)) as zf:
            self.assertEqual(zf.namelist(), [f"{AIO_ID}/addon.xml"])
            self.assertEqual(zf.infolist()[0].date_time, (1980, 1, 1, 0, 0, 0))
        addon = zip_addon(bootstrap, AIO_ID)
        self.assertEqual(addon.get("version"), BOOTSTRAP_VERSION)
        bootstrap_dirs = addon.findall("extension/dir")
        production_dir = manifest(INITIAL_VERSION).find("extension/dir")
        self.assertEqual(len(bootstrap_dirs), 1)
        self.assertEqual(ET.canonicalize(ET.tostring(bootstrap_dirs[0]), strip_text=True),
                         ET.canonicalize(ET.tostring(production_dir), strip_text=True))

    def test_preserves_upstream_metadata_with_relative_path(self):
        files = self.build(self.entry)
        addon = next(iter(self.read_catalogs(files, "upstream").values()))[0]
        original = zip_addon(self.original, REPO_ID)
        self.assertEqual(addon.attrib, original.attrib)
        self.assertEqual(catalog_path(addon), f"{REPO_ID}.zip")
        self.assertEqual(addon.findtext("extension/description"), "Original description")
        self.assertEqual(addon.findtext("extension/dir/info"), f"{NATIVE}old.xml")
        self.assertNotIn(NATIVE + "old.xml", self.upstream.requests)

    def test_repository_catalog_is_filtered_and_version_is_taken_from_zip(self):
        source = {"type": "catalog", "url": BASE + "index.xml", "data": BASE}
        item = entry(source=source)
        package_name = BASE + f"{REPO_ID}/{REPO_ID}-2.1.0.zip"
        self.upstream.responses[source["url"]] = catalog([
            video_manifest("plugin.video.from.upstream"), repo_manifest("repository.other"),
            repo_manifest(version="1.5.0"), repo_manifest(),
        ])
        self.upstream.responses[package_name] = self.original
        files = self.build(item)
        addons = next(iter(self.read_catalogs(files, "upstream").values()))
        self.assertEqual([addon.get("id") for addon in addons], [REPO_ID])
        self.assertEqual(catalog_path(addons[0]), package_name.removeprefix(BASE))
        self.upstream.responses[package_name] = addon_zip(REPO_ID, xml_bytes(repo_manifest(version="3.0.0")))
        with self.assertRaisesRegex(BuildError, "does not match ZIP version"):
            self.build(item)

    def test_repository_only_policy(self):
        self.upstream.package(self.entry, video_manifest(REPO_ID))
        with self.assertRaisesRegex(BuildError, "Unexpected functional extensions"):
            self.build(self.entry)

    def test_explicit_exception_uses_encoded_release_asset_and_zip_version(self):
        item = entry(NETFLIX_ID, base=NETFLIX_BASE, kind="direct-addon",
                     source={"type": "github-release", "url": NETFLIX_LATEST})
        asset = "plugin.video.netflix-release+fixture.zip"
        url = NETFLIX_BASE + "release-tag/" + asset.replace("+", "%2B")
        package = addon_zip(NETFLIX_ID, xml_bytes(video_manifest()))
        release = {
            "tag_name": "release-tag", "draft": False, "prerelease": False,
            "assets": [{"name": asset, "browser_download_url": url, "digest": "sha256:" + sha256(package)}],
        }
        self.upstream.responses[NETFLIX_LATEST] = json.dumps(release).encode()
        self.upstream.responses[url] = package
        addon, info = resolve_entry(config_entries(config(item))[0], self.upstream)
        self.assertEqual(addon.get("version"), "2.0.6")
        self.assertEqual(catalog_path(addon), url.removeprefix(NETFLIX_BASE))
        self.assertEqual(info["url"], url)
        files = self.build(item)
        self.assertEqual(next(iter(self.read_catalogs(files, "upstream").values()))[0].get("id"), NETFLIX_ID)
        release["assets"][0]["digest"] = "sha256:" + "0" * 64
        self.upstream.responses[NETFLIX_LATEST] = json.dumps(release).encode()
        with self.assertRaisesRegex(BuildError, "asset digest mismatch"):
            self.build(item)

    def test_failed_upstream_leaves_previous_snapshot_intact(self):
        first = self.build(self.entry)
        previous = self.save("published", first)
        del self.upstream.responses[self.entry["source"]["url"]]
        with self.assertRaisesRegex(BuildError, "retained.*\n.*HTTP 404"):
            self.build(self.entry, previous=previous)
        for path, contents in first.items():
            self.assertEqual((previous / path).read_bytes(), contents)

    def test_metadata_compatibility_checks_native_directory_and_python_api(self):
        addon = repo_manifest()
        addon.find("extension/dir[@minversion='21.0.0']").set("maxversion", "21.3.0")
        self.upstream.package(self.entry, addon)
        with self.assertRaisesRegex(BuildError, "No native repository directory selected for Kodi API 21.90.902"):
            self.build(self.entry)
        compatible = deepcopy(self.entry)
        compatible["route"]["max_kodi"] = "21.3.0"
        self.build(compatible)
        requires = ET.SubElement(addon, "requires")
        dependency = ET.SubElement(requires, "import", addon="xbmc.python")
        for attributes in [{"version": "99.0.0"}, {"version": "2.25.0"},
                           {"version": "99.0.0", "minversion": "3.0.2"}]:
            dependency.attrib.update(attributes)
            self.upstream.package(self.entry, addon)
            with self.assertRaisesRegex(BuildError, "requires xbmc.python"):
                self.build(compatible)
        dependency.set("minversion", "3.0.0")
        self.upstream.package(self.entry, addon)
        self.build(compatible)

    def test_catalog_only_changes_reuse_version_and_keep_removed_route(self):
        first = self.build(self.entry)
        previous = self.save("one", first)
        self.upstream.package(self.entry, repo_manifest(version="2.2.0"))
        refreshed = self.build(self.entry, previous=previous)
        self.assertEqual(refreshed[package_file(INITIAL_VERSION)], first[package_file(INITIAL_VERSION)])
        another = entry("repository.second")
        self.upstream.package(another, repo_manifest(another["id"]))
        shared = self.build(self.entry, another, previous=previous)
        self.assertEqual(shared[package_file(INITIAL_VERSION)], first[package_file(INITIAL_VERSION)])
        self.assertEqual(len(next(iter(self.read_catalogs(shared, "upstream").values()))), 2)
        self.upstream.requests.clear()
        removed = self.build(dict(self.entry, enabled=False), previous=previous)
        self.assertEqual(removed[package_file(INITIAL_VERSION)], first[package_file(INITIAL_VERSION)])
        self.assertEqual(list(self.read_catalogs(removed, "upstream").values()), [[]])
        self.assertEqual(set(self.read_catalogs(first, "upstream")), set(self.read_catalogs(removed, "upstream")))
        self.assertEqual(self.upstream.requests, [])

    def test_new_route_increments_version_keeps_previous_packages(self):
        first = self.build(self.entry)
        previous = self.save("original", first)
        another = entry("repository.second", base="https://another.example/packages/")
        self.upstream.package(another, repo_manifest(another["id"]))
        updated = self.build(self.entry, another, previous=previous)
        self.assertEqual(updated, self.build(another, self.entry, previous=previous))
        self.assertEqual(updated[package_file(INITIAL_VERSION)], first[package_file(INITIAL_VERSION)])
        self.assertIn(package_file("1.0.1"), updated)
        new_aio = zip_addon(updated[package_file("1.0.1")], AIO_ID)
        self.assertEqual(new_aio.get("version"), "1.0.1")
        self.assertEqual(len(new_aio.findall("extension/dir")), 3)
        self.assertEqual(next(iter(self.read_catalogs(updated, "self").values()))[0].get("version"), "1.0.1")

    def test_invalid_previous_state_is_not_reset(self):
        previous = self.save("history", self.build(self.entry))
        (previous / package_file(INITIAL_VERSION)).write_bytes(b"damaged")
        with self.assertRaisesRegex(BuildError, "Invalid historical AIO package"):
            self.build(self.entry, previous=previous)
        (previous / "state.json").unlink()
        with self.assertRaisesRegex(BuildError, "Cannot read previous distribution state"):
            self.build(self.entry, previous=previous)

    def test_rejects_upstream_downgrades(self):
        previous = self.save("before", self.build(self.entry))
        self.upstream.package(self.entry, repo_manifest(version="1.0"))
        with self.assertRaisesRegex(BuildError, "version decreased"):
            self.build(self.entry, previous=previous)

    def test_rejects_bad_zip_structure(self):
        self.upstream.responses[self.entry["source"]["url"]] = addon_zip("wrong.id", xml_bytes(repo_manifest()))
        with self.assertRaisesRegex(BuildError, "Unexpected ZIP member"):
            self.build(self.entry)

    def test_publisher_archive_root_keeps_manifest_identity_and_limits_sidecars(self):
        root = "Publisher-installer"
        item = entry(source={"type": "zip", "url": BASE + "installer.zip", "archive_root": root})
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as archive:
            archive.writestr(f"{root}/addon.xml", xml_bytes(repo_manifest()))
            archive.writestr(f"__MACOSX/._{root}", b"sidecar")
            archive.writestr(f"__MACOSX/{root}/._addon.xml", b"sidecar")
        self.upstream.responses[item["source"]["url"]] = data.getvalue()
        addon, _ = resolve_entry(config_entries(config(item))[0], self.upstream)
        self.assertEqual(addon.get("id"), REPO_ID)
        self.assertEqual(catalog_path(addon), "installer.zip")
        with zipfile.ZipFile(data, "a") as archive:
            archive.writestr(f"__MACOSX/{root}/addon.xml", b"unexpected")
        with self.assertRaisesRegex(BuildError, "Unexpected ZIP member"):
            zip_addon(data.getvalue(), REPO_ID, archive_root=root)


if __name__ == "__main__":
    unittest.main()
