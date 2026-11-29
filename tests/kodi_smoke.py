"""Exercise Kodi's native update from the published snapshot under Xvfb."""

import argparse
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import tempfile
import time
from urllib.error import URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from tools import build
from tools.build import AIO_ID, BOOTSTRAP_NAME, DISTRIBUTION_URL, NAME, NETFLIX_ID, package_file
from tools.kodi import ZIP_LIMIT, compare_versions, fetch, kodi_version, sha256, zip_addon


SOURCE_NAME = "DMNC smoke fixtures"
RPC = "http://127.0.0.1:18082/jsonrpc"
PROXY = "http://127.0.0.1:18081"
PUBLISHED_VERSION = "1.0.0"
CANDIDATE_VERSION = "1.0.1"
PUBLISHED_SHA256 = "08b342329de74a77ebefa9a6f8683f3eef84b53ea96ab8f0a339f059d394ad6f"
A4K_ID = "repository.a4ksubtitles"
MANUAL_NETFLIX_VERSION = "1.23.5+matrix.1"
MANUAL_NETFLIX_URL = (
    "https://github.com/CastagnaIT/plugin.video.netflix/releases/download/v1.23.5/"
    "plugin.video.netflix-1.23.5%2Bmatrix.1.zip"
)
MANUAL_NETFLIX_SHA256 = "5e91c9817bb8a16e82254c4c151929e2aa0064e7a6cf780902a46a825b4e541e"


def kodi_action(action):
    subprocess.run(["kodi-send", f"--action={action}"], check=True, stdout=subprocess.DEVNULL)


def rpc(method, **params):
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    request = Request(RPC, data=payload, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=2) as response:
        return json.load(response).get("result")


def await_kodi(description, condition, timeout=40):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if result := condition():
                print(description, flush=True)
                return result
        except (URLError, TimeoutError, sqlite3.OperationalError):
            pass
        time.sleep(0.25)
    raise RuntimeError(f"Timed out waiting for {description}")


def select_item(label, controls):
    items = {f"Container({control}).ListItemAbsolute({index}).Label": (control, index)
             for control in controls for index in range(16)}

    def find():
        values = rpc("XBMC.GetInfoLabels", labels=list(items)) or {}
        return next((position for item, position in items.items() if label == values.get(item)), None)

    try:
        control, index = await_kodi(f"Kodi list item {label}", find)
    except RuntimeError:
        context = ["System.CurrentWindow", "Container.FolderPath", "ListItem.Label"]
        print("Kodi window", rpc("XBMC.GetInfoLabels", labels=context), flush=True)
        print("Kodi list labels", rpc("XBMC.GetInfoLabels", labels=list(items)), flush=True)
        raise
    kodi_action(f"SetFocus({control},{index},absolute)")
    time.sleep(0.25)
    rpc("Input.Select")


def prepare_profile(profile, source, trust_bundle):
    userdata = profile / "userdata"
    if profile.exists():
        raise RuntimeError("Kodi smoke test needs a fresh profile on a disposable runner")
    userdata.mkdir(parents=True)
    values = {
        "addons.unknownsources": "true",
        "services.esenabled": "true",
        "services.webserver": "true",
        "services.webserverauthentication": "false",
        "services.webserverport": "18082",
    }
    settings = ET.Element("settings", version="2")
    for name, value in values.items():
        ET.SubElement(settings, "setting", id=name).text = value
    ET.ElementTree(settings).write(userdata / "guisettings.xml", encoding="utf-8")
    sources = ET.Element("sources")
    item = ET.SubElement(ET.SubElement(sources, "files"), "source")
    ET.SubElement(item, "name").text = SOURCE_NAME
    ET.SubElement(item, "path", pathversion="1").text = f"{source}/"
    ET.ElementTree(sources).write(userdata / "sources.xml", encoding="utf-8")
    advanced = ET.Element("advancedsettings")
    ET.SubElement(ET.SubElement(advanced, "network"), "catrustfile").text = str(trust_bundle)
    ET.ElementTree(advanced).write(userdata / "advancedsettings.xml", encoding="utf-8")


def check_version(addon_id, version, timeout=75):
    def matches():
        result = rpc("Addons.GetAddonDetails", addonid=addon_id, properties=["version", "enabled"])
        if result:
            addon = result["addon"]
            return addon["enabled"] and addon["version"] == version
        return False

    await_kodi(f"{addon_id} enabled at {version}", matches, timeout=timeout)


def database_query(profile, sql, *parameters):
    database = addon_database(profile)
    if database is None:
        return []
    with sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True) as connection:
        return connection.execute(sql, parameters).fetchall()


def addon_database(profile):
    databases = sorted((profile / "userdata" / "Database").glob("Addons*.db"))
    return databases[-1] if databases else None


def repository_catalog(profile, repository_id=AIO_ID):
    return {row[0] for row in database_query(profile, """
        SELECT addons.addonID FROM addons
        JOIN addonlinkrepo ON addons.id = addonlinkrepo.idAddon
        JOIN repo ON repo.id = addonlinkrepo.idRepo
        WHERE repo.addonID = ?
    """, repository_id)}


def catalog_versions(profile, repository_id, addon_id):
    return [row[0] for row in database_query(profile, """
        SELECT addons.version FROM addons
        JOIN addonlinkrepo ON addons.id = addonlinkrepo.idAddon
        JOIN repo ON repo.id = addonlinkrepo.idRepo
        WHERE repo.addonID = ? AND addons.addonID = ?
    """, repository_id, addon_id)]


def install_zip(filename):
    kodi_action("InstallFromZip")
    select_item(SOURCE_NAME, (450,))
    select_item(filename, (450,))


def window_active(window):
    label = f"Window.IsActive({window})"
    return rpc("XBMC.GetInfoBooleans", booleans=[label]) == {label: True}


def open_repository_info(name):
    modal = "System.HasActiveModalDialog"
    request_until("Kodi's navigation is free of modal dialogs",
                  lambda: rpc("XBMC.GetInfoBooleans", booleans=[modal]) == {modal: False},
                  "Dialog.Close(all,true)")
    request_until("Kodi returned to Home", lambda: window_active("home"), "ActivateWindow(Home)")
    request_until("Kodi opened the add-on browser root", lambda: window_active("addonbrowser"),
                  "ActivateWindow(AddonBrowser,addons://)")
    select_item("My add-ons", (50, 52, 55))
    select_item("Add-on repository", (50, 52, 55))
    select_item(name, (50, 52, 55))
    await_kodi(f"Kodi information for {name}", lambda: window_active("addoninformation"))


def select_repository_version(name, version):
    open_repository_info(name)
    kodi_action("SendClick(addoninformation,14)")
    select_item(f"Version {version}", (6, 3))


def install_bootstrap(profile):
    auto_updates = rpc("Settings.GetSettingValue", setting="general.addonupdates")
    if auto_updates != {"value": 0}:
        raise RuntimeError(f"Expected Kodi's default automatic update policy: {auto_updates}")
    install_zip(BOOTSTRAP_NAME)
    await_kodi("bootstrap origin recorded", lambda: database_query(
        profile, "SELECT origin FROM installed WHERE addonID = ?", AIO_ID) == [(AIO_ID,)])
    request_until("Kodi sees AIO 1.0.0 in the catalog",
                  lambda: catalog_versions(profile, AIO_ID, AIO_ID) == [PUBLISHED_VERSION])
    await_native_refresh(profile)
    check_version(AIO_ID, "0.0.1")
    await_kodi("Kodi pinned the bootstrap", lambda: database_query(
        profile, "SELECT updateRule FROM update_rules WHERE addonID = ?", AIO_ID) == [(2,)])
    select_repository_version(NAME, PUBLISHED_VERSION)
    check_version(AIO_ID, PUBLISHED_VERSION)
    await_kodi("Kodi cleared the bootstrap pin after Versions selection",
               lambda: not database_query(profile, "SELECT updateRule FROM update_rules WHERE addonID = ?", AIO_ID))


def publish_stage(fixtures, stage):
    marker = fixtures / "next-stage"
    marker.write_text(f"{stage}\n", encoding="ascii")
    marker.replace(fixtures / "stage")


def request_until(description, condition, action="UpdateAddonRepos"):
    next_request = 0

    def check():
        nonlocal next_request
        if condition():
            return True
        if time.monotonic() >= next_request:
            kodi_action(action)
            next_request = time.monotonic() + 5
        return False

    await_kodi(description, check, timeout=75)


def install_from_catalog(addon_id, version):
    dialog = "Window.IsActive(yesnodialog)"
    try:
        request_until(f"Kodi offers to install {addon_id}",
                      lambda: rpc("XBMC.GetInfoBooleans", booleans=[dialog]) == {dialog: True},
                      f"InstallAddon({addon_id})")
    except RuntimeError:
        print("Add-on details", rpc("Addons.GetAddonDetails", addonid=addon_id,
                                    properties=["version", "enabled"]), flush=True)
        print("Kodi window", rpc("GUI.GetProperties", properties=["currentwindow", "currentcontrol"]), flush=True)
        raise
    kodi_action("SendClick(yesnodialog,11)")
    check_version(addon_id, version, timeout=150)


def check_live_repositories(profile, upstreams):
    expected = {AIO_ID, *upstreams}
    request_until("the live selection appears in AIO", lambda: repository_catalog(profile) == expected)
    for addon_id, upstream in upstreams.items():
        if addon_id != NETFLIX_ID:
            install_from_catalog(addon_id, kodi_version(upstream["version"]))
            await_kodi(f"{addon_id} uses its own origin", lambda: database_query(
                profile, "SELECT origin FROM installed WHERE addonID = ?", addon_id) == [(addon_id,)])
    for repository, addon in (("repository.jellyfin.kodi", "plugin.video.jellyfin"),
                              (A4K_ID, "service.subtitles.a4ksubtitles")):
        request_until(f"Kodi found {addon} in the installed repository",
                      lambda: addon in repository_catalog(profile, repository))


def check_netflix_installation(profile, upstream):
    await_kodi("Netflix uses the AIO origin", lambda: database_query(
        profile, "SELECT origin FROM installed WHERE addonID = ?", NETFLIX_ID) == [(AIO_ID,)])
    cached = profile / "addons" / "packages" / unquote(Path(urlsplit(upstream["url"]).path).name)
    if sha256(cached.read_bytes()) != upstream["sha256"]:
        raise RuntimeError("Kodi's Netflix package does not match the original release")
    print(f"Kodi cached the byte-identical Netflix release ZIP for {upstream['version']}", flush=True)
    manifest = ET.parse(profile / "addons" / NETFLIX_ID / "addon.xml").getroot()
    for dependency in manifest.findall("requires/import"):
        addon_id = dependency.get("addon")
        if dependency.get("optional") == "true" or addon_id in {"xbmc.python", "xbmc.addon"}:
            continue
        details = rpc("Addons.GetAddonDetails", addonid=addon_id, properties=["version", "enabled"])
        if not details or not details["addon"]["enabled"]:
            raise RuntimeError(f"Missing enabled Netflix dependency: {addon_id}")
        version = details["addon"]["version"]
        minimum = dependency.get("minversion") or dependency.get("version") or "0.0.0"
        if compare_versions(version, minimum) < 0:
            raise RuntimeError(f"Netflix dependency {addon_id} is {version} and requires {minimum}")
        print(f"Resolved Netflix dependency {addon_id} {version}", flush=True)


def await_native_refresh(profile):
    log = profile / "temp" / "kodi.log"
    offset = log.stat().st_size

    def finished():
        with log.open("rb") as stream:
            stream.seek(offset)
            # Kodi logs the next check after it selects and installs automatic updates.
            _, _, after_refresh = stream.read().partition(b"CRepositoryUpdater: done.")
            return b"CRepositoryUpdater: checking in " in after_refresh

    request_until("Kodi completed a repository refresh", finished)


def check_existing_netflix(profile, installers, fixtures, upstreams, trust_bundle):
    latest = kodi_version(upstreams[NETFLIX_ID]["version"])
    if compare_versions(latest, MANUAL_NETFLIX_VERSION) <= 0:
        raise RuntimeError("AIO must offer a newer Netflix version for the manual installation test")
    pkg = fetch(MANUAL_NETFLIX_URL, ZIP_LIMIT)
    if sha256(pkg) != MANUAL_NETFLIX_SHA256 or zip_addon(pkg, NETFLIX_ID).get("version") != MANUAL_NETFLIX_VERSION:
        raise RuntimeError("The original manual Netflix fixture has changed")
    filename = unquote(Path(urlsplit(MANUAL_NETFLIX_URL).path).name)
    (installers / filename).write_bytes(pkg)
    prepare_profile(profile, installers, trust_bundle)
    player = start_player()
    try:
        await_kodi("Kodi ready for the manual Netflix scenario", lambda: rpc("JSONRPC.Ping") == "pong", timeout=60)
        request_until("Kodi's official add-on catalog is available", lambda: repository_catalog(profile, "repository.xbmc.org"))
        install_zip(filename)
        check_version(NETFLIX_ID, MANUAL_NETFLIX_VERSION, timeout=150)
        installation = database_query(profile, "SELECT origin, installDate, lastUpdated FROM installed WHERE addonID = ?",
                                      NETFLIX_ID)
        if len(installation) != 1 or installation[0][0]:
            raise RuntimeError(f"Expected manual Netflix with no repository origin: {installation}")
        install_bootstrap(profile)
        upgrade_aio(profile, fixtures, upstreams[NETFLIX_ID])
        await_native_refresh(profile)
        check_version(NETFLIX_ID, MANUAL_NETFLIX_VERSION)
        if database_query(profile, "SELECT updateRule FROM update_rules WHERE addonID = ?", NETFLIX_ID):
            raise RuntimeError("An update rule could have prevented a manual Netflix replacement")
        if database_query(profile, "SELECT origin, installDate, lastUpdated FROM installed WHERE addonID = ?",
                          NETFLIX_ID) != installation:
            raise RuntimeError("Kodi replaced or relinked the manual Netflix installation")
        print("The existing manual Netflix version and empty origin were preserved", flush=True)
    finally:
        stop_player(player)


def start_player():
    if not listeners_closed():
        raise RuntimeError("Kodi smoke test ports are already in use")
    env = os.environ.copy()
    env.pop("DMNC_GITHUB_TOKEN", None)
    env.update(https_proxy=PROXY, no_proxy="127.0.0.1,localhost")
    return subprocess.Popen(["kodi", "--windowing=x11", "--debug"], start_new_session=True, env=env)


def listeners_closed():
    try:
        with socket.create_connection(("127.0.0.1", 18082), timeout=0.25):
            return False
    except OSError:
        pass
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as event_port:
        try:
            event_port.bind(("127.0.0.1", 9777))
        except OSError:
            return False
    return True


def stop_player(player):
    def exited():
        player.poll()
        try:
            os.killpg(player.pid, 0)
        except ProcessLookupError:
            return listeners_closed()
        return False

    if exited():
        return
    try:
        rpc("Application.Quit")
    except (URLError, TimeoutError):
        pass
    for signal_to_send in (None, signal.SIGTERM, signal.SIGKILL):
        if signal_to_send is not None:
            try:
                os.killpg(player.pid, signal_to_send)
            except ProcessLookupError:
                pass
        try:
            await_kodi("Kodi process group stopped", exited, timeout=8)
            return
        except RuntimeError:
            if signal_to_send == signal.SIGKILL:
                raise


def prepare_snapshots(fixtures, published):
    original, _ = build.checked_state(published)
    historical_package = package_file(PUBLISHED_VERSION)
    if original["version"] != PUBLISHED_VERSION or sha256(
            (published / historical_package).read_bytes()) != PUBLISHED_SHA256:
        raise RuntimeError("The baseline is not the original published AIO 1.0.0")
    shutil.copytree(published, fixtures / "stage-1")
    config = Path("repositories.json")
    candidate = build.build(build.config_entries(build.parse_json(config.read_bytes(), config)), previous=published)
    released = json.loads(candidate[Path("state.json")])
    if released["version"] != CANDIDATE_VERSION:
        raise RuntimeError(f"Expected AIO {CANDIDATE_VERSION}, got {released['version']}")
    for path in (historical_package, Path(f"{historical_package}.sha256")):
        if candidate[path] != (published / path).read_bytes():
            raise RuntimeError(f"Published package endpoint changed: {path}")
    retired_routes = {build.route_from_json(route) for route in original["routes"]
                      if "github.com/atrHusK/" in route["data"]}
    if len(retired_routes) != 1:
        raise RuntimeError("The 1.0.0 atrHusK route is missing")
    for data in original["routes"]:
        route = build.route_from_json(data)
        path = Path("upstream") / route.slug / "addons.xml"
        if candidate[path.with_suffix(".xml.sha256")] != (sha256(candidate[path]) + "\n").encode():
            raise RuntimeError(f"Invalid historical catalog checksum: {path}")
        if route in retired_routes and len(ET.fromstring(candidate[path])):
            raise RuntimeError(f"The retired atrHusK catalog is not empty: {path}")
    build.write_snapshot(fixtures / "stage-2", candidate)
    print("Verified the original 1.0.0 ZIP and all historical distribution routes", flush=True)
    return original["upstreams"], released["upstreams"]


def start_snapshot_proxy(fixtures):
    proxy_config = fixtures / "proxy"
    ca = proxy_config / "mitmproxy-ca-cert.pem"
    env = os.environ.copy()
    env.pop("DMNC_GITHUB_TOKEN", None)
    env.update(DMNC_KODI_SNAPSHOTS=str(fixtures), DMNC_KODI_DISTRIBUTION=DISTRIBUTION_URL)
    addon = Path(__file__).with_name("kodi_snapshot_proxy.py")
    proxy = subprocess.Popen([
        "mitmdump", "--quiet", "--listen-host", "127.0.0.1", "--listen-port", "18081",
        "--allow-hosts", r"^raw\.githubusercontent\.com(?::443)?$",
        "--set", f"confdir={proxy_config}", "--set", "upstream_cert=false",
        "--set", "connection_strategy=lazy", "-s", str(addon),
    ], env=env)
    try:
        await_kodi("test HTTPS proxy certificate ready", lambda: ca.is_file(), timeout=30)
        # Curl must also trust the ordinary upstream HTTPS certificates.
        bundle = fixtures / "ca-bundle.pem"
        bundle.write_bytes(Path("/etc/ssl/certs/ca-certificates.crt").read_bytes() + b"\n" + ca.read_bytes())
        return proxy, bundle
    except BaseException:
        proxy.terminate()
        proxy.wait(timeout=10)
        raise


def upgrade_aio(profile, fixtures, netflix):
    publish_stage(fixtures, 2)
    request_until("AIO discovered the 1.0.1 candidate", lambda: catalog_versions(
        profile, AIO_ID, AIO_ID) == [CANDIDATE_VERSION])
    check_version(AIO_ID, CANDIDATE_VERSION)
    if sha256((profile / "addons" / "packages" / package_file(CANDIDATE_VERSION).name).read_bytes()) != sha256(
            (fixtures / "stage-2" / package_file(CANDIDATE_VERSION)).read_bytes()):
        raise RuntimeError("Kodi did not install the byte-identical 1.0.1 candidate")
    request_until("AIO exposes the lekma catalog", lambda: catalog_versions(
        profile, AIO_ID, NETFLIX_ID) == [kodi_version(netflix["version"])])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("published", type=Path, help="extracted production distribution at e7ed079")
    args = parser.parse_args()
    profile = Path.home() / ".kodi"
    with tempfile.TemporaryDirectory(prefix="dmnc-kodi-smoke-") as directory:
        fixtures = Path(directory)
        previous, upstreams = prepare_snapshots(fixtures, args.published)
        installers = fixtures / "installers"
        installers.mkdir()
        shutil.copyfile(BOOTSTRAP_NAME, installers / BOOTSTRAP_NAME)
        publish_stage(fixtures, 1)
        proxy, trust_bundle = start_snapshot_proxy(fixtures)
        player = None
        try:
            prepare_profile(profile, installers, trust_bundle)
            player = start_player()
            await_kodi("Kodi JSON-RPC ready", lambda: rpc("JSONRPC.Ping") == "pong", timeout=60)
            install_bootstrap(profile)
            cached = profile / "addons" / "packages" / package_file(PUBLISHED_VERSION).name
            if sha256(cached.read_bytes()) != PUBLISHED_SHA256:
                raise RuntimeError("Kodi did not install the published 1.0.0 ZIP")
            request_until("Kodi loaded the published catalog", lambda: repository_catalog(profile) == {AIO_ID, *previous})
            install_from_catalog(NETFLIX_ID, kodi_version(previous[NETFLIX_ID]["version"]))
            check_netflix_installation(profile, previous[NETFLIX_ID])
            upgrade_aio(profile, fixtures, upstreams[NETFLIX_ID])
            check_version(NETFLIX_ID, kodi_version(upstreams[NETFLIX_ID]["version"]), timeout=150)
            check_netflix_installation(profile, upstreams[NETFLIX_ID])
            check_live_repositories(profile, upstreams)
            stop_player(player)
            player = None
            profile.rename(fixtures / "first-profile")
            publish_stage(fixtures, 1)
            check_existing_netflix(profile, installers, fixtures, upstreams, trust_bundle)
        except RuntimeError:
            for table in ("installed", "repo", "update_rules"):
                print(table, database_query(profile, f"SELECT * FROM {table} WHERE addonID LIKE ?",
                                            "repository.dmnc.%"), flush=True)
            raise
        finally:
            if player is not None:
                stop_player(player)
            proxy.terminate()
            proxy.wait(timeout=10)


if __name__ == "__main__":
    main()
