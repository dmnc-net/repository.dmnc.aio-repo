"""Exercise Kodi's ZIP installer and updater under Xvfb on a fresh runner."""

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.parse import unquote, urlsplit
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from tools.build import AIO_ID, BOOTSTRAP_NAME, NAME, NETFLIX_ID
from tools.kodi import ZIP_LIMIT, compare_versions, fetch, kodi_version, sha256, zip_addon


FIRST = "repository.dmnc.fixture-one"
SECOND = "repository.dmnc.fixture-two"
SOURCE_NAME = "DMNC smoke fixtures"
RPC = "http://127.0.0.1:18082/jsonrpc"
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


def prepare_profile(profile, source):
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
    request_until("Kodi sees AIO 1.0.0 in the catalog", lambda: catalog_versions(profile, AIO_ID, AIO_ID) == ["1.0.0"])
    await_native_refresh(profile)
    check_version(AIO_ID, "0.0.1")
    await_kodi("Kodi pinned the bootstrap", lambda: database_query(
        profile, "SELECT updateRule FROM update_rules WHERE addonID = ?", AIO_ID) == [(2,)])
    select_repository_version(NAME, "1.0.0")
    check_version(AIO_ID, "1.0.0")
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


def check_catalog_changes(profile, fixtures, expected):
    publish_stage(fixtures, 2)
    request_until("fixture-one appears in AIO", lambda: repository_catalog(profile) == expected | {FIRST})
    check_version(AIO_ID, "1.0.1")
    install_from_catalog(FIRST, "1.0.0")
    await_kodi("fixture-one uses its own origin", lambda: database_query(
        profile, "SELECT origin FROM installed WHERE addonID = ?", FIRST) == [(FIRST,)])

    publish_stage(fixtures, 3)
    request_until("fixture-one was removed from AIO",
                  lambda: repository_catalog(profile) == expected | {SECOND})
    check_version(AIO_ID, "1.0.1")
    check_version(FIRST, "1.0.0")
    request_until("fixture-one offers a native upstream update",
                  lambda: catalog_versions(profile, FIRST, FIRST) == ["1.0.1"])
    select_repository_version(FIRST, "1.0.1")
    check_version(FIRST, "1.0.1")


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
    jellyfin = "repository.jellyfin.kodi"
    if jellyfin in upstreams:
        request_until("Kodi refreshed the installed Jellyfin repository",
                      lambda: "plugin.video.jellyfin" in repository_catalog(profile, jellyfin))
    return expected


def check_netflix_installation(profile, upstream):
    install_from_catalog(NETFLIX_ID, kodi_version(upstream["version"]))
    await_kodi("Netflix uses the AIO origin", lambda: database_query(
        profile, "SELECT origin FROM installed WHERE addonID = ?", NETFLIX_ID) == [(AIO_ID,)])
    cached = profile / "addons" / "packages" / unquote(Path(urlsplit(upstream["url"]).path).name)
    if sha256(cached.read_bytes()) != upstream["sha256"]:
        raise RuntimeError("Kodi's Netflix package does not match the original release")
    print("Kodi cached the byte-identical atrHusK release ZIP", flush=True)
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


def check_existing_netflix(profile, installers, fixtures, upstreams):
    latest = kodi_version(upstreams[NETFLIX_ID]["version"])
    if compare_versions(latest, MANUAL_NETFLIX_VERSION) <= 0:
        raise RuntimeError("AIO must offer a newer Netflix version for the manual installation test")
    pkg = fetch(MANUAL_NETFLIX_URL, ZIP_LIMIT)
    if sha256(pkg) != MANUAL_NETFLIX_SHA256 or zip_addon(pkg, NETFLIX_ID).get("version") != MANUAL_NETFLIX_VERSION:
        raise RuntimeError("The original manual Netflix fixture has changed")
    filename = unquote(Path(urlsplit(MANUAL_NETFLIX_URL).path).name)
    installers.mkdir()
    (installers / filename).write_bytes(pkg)
    shutil.copyfile(fixtures / "stage-1" / BOOTSTRAP_NAME, installers / BOOTSTRAP_NAME)
    prepare_profile(profile, installers)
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
        request_until("AIO offers the newer Netflix release",
                      lambda: catalog_versions(profile, AIO_ID, NETFLIX_ID) == [latest])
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


def main():
    profile = Path.home() / ".kodi"
    with tempfile.TemporaryDirectory(prefix="dmnc-kodi-smoke-") as directory:
        fixtures = Path(directory)
        prepare_profile(profile, fixtures / "stage-1")
        server = subprocess.Popen([sys.executable, "-m", "tests.serve_kodi_fixture", directory,
                                   "--live-upstreams"])
        player = None

        def fixture_ready():
            if server.poll() is not None:
                raise RuntimeError(f"Fixture server exited with status {server.returncode}")
            return (fixtures / "stage").is_file()

        try:
            await_kodi("fixture and live snapshot ready", fixture_ready, timeout=120)
            upstreams = json.loads((fixtures / "stage-1/state.json").read_text(encoding="utf-8"))["upstreams"]
            player = start_player()
            await_kodi("Kodi JSON-RPC ready", lambda: rpc("JSONRPC.Ping") == "pong", timeout=60)
            install_bootstrap(profile)
            expected = check_live_repositories(profile, upstreams)
            check_netflix_installation(profile, upstreams[NETFLIX_ID])
            check_catalog_changes(profile, fixtures, expected)
            stop_player(player)
            player = None
            profile.rename(fixtures / "first-profile")
            publish_stage(fixtures, 1)
            check_existing_netflix(profile, fixtures / "manual-installers", fixtures, upstreams)
        except RuntimeError:
            for table in ("installed", "repo", "update_rules"):
                print(table, database_query(profile, f"SELECT * FROM {table} WHERE addonID LIKE ?",
                                            "repository.dmnc.%"), flush=True)
            raise
        finally:
            if player is not None:
                stop_player(player)
            server.terminate()
            server.wait(timeout=5)


if __name__ == "__main__":
    main()
