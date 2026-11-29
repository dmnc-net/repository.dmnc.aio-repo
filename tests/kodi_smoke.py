"""Exercise Kodi's ZIP installer and updater under Xvfb on a fresh runner."""

import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from tools.build import AIO_ID, BOOTSTRAP_NAME, NETFLIX_ID
from tools.kodi import kodi_version


FIRST = "repository.dmnc.fixture-one"
SECOND = "repository.dmnc.fixture-two"
SOURCE_NAME = "DMNC smoke fixtures"
RPC = "http://127.0.0.1:18082/jsonrpc"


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
        "general.addonupdates": "0",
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


def check_version(addon_id, version):
    def matches():
        result = rpc("Addons.GetAddonDetails", addonid=addon_id, properties=["version", "enabled"])
        if result:
            addon = result["addon"]
            return addon["enabled"] and addon["version"] == version
        return False

    await_kodi(f"{addon_id} enabled at {version}", matches, timeout=75)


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


def install_bootstrap(profile):
    kodi_action("InstallFromZip")
    select_item(SOURCE_NAME, (450,))
    select_item(BOOTSTRAP_NAME, (450,))
    check_version(AIO_ID, "0.0.1")
    await_kodi("bootstrap origin recorded", lambda: database_query(
        profile, "SELECT origin FROM installed WHERE addonID = ?", AIO_ID) == [(AIO_ID,)])
    await_kodi("Kodi pinned the bootstrap", lambda: database_query(
        profile, "SELECT updateRule FROM update_rules WHERE addonID = ?", AIO_ID) == [(2,)])


def simulate_enabling_auto_update(profile, addon_id):
    # Kodi is stopped. Clear only this add-on's PIN_OLD_VERSION in the
    # disposable profile, equivalent to enabling Auto-update in add-on info.
    with sqlite3.connect(addon_database(profile)) as connection:
        deleted = connection.execute(
            "DELETE FROM update_rules WHERE addonID = ? AND updateRule = 2", (addon_id,)).rowcount
        if deleted != 1:
            raise RuntimeError(f"Expected a version pin for {addon_id}")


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


def install_first_repository(profile):
    request_until("AIO sees the production package", lambda: AIO_ID in repository_catalog(profile))
    check_version(AIO_ID, "1.0.0")
    await_kodi("fixture-one appears in AIO", lambda: FIRST in repository_catalog(profile))
    install_repository(FIRST, "1.0.0")
    await_kodi("fixture-one origin recorded and version pinned", lambda: database_query(
        profile, "SELECT origin FROM installed WHERE addonID = ?", FIRST) == [(FIRST,)]
        and database_query(profile, "SELECT updateRule FROM update_rules WHERE addonID = ?", FIRST) == [(2,)])
    if database_query(profile, "SELECT updateRule FROM update_rules WHERE addonID = ?", AIO_ID):
        raise RuntimeError("Installing the current AIO version did not clear its version pin")


def check_catalog_changes(profile, fixtures):
    request_until("fixture-two appears in AIO", lambda: SECOND in repository_catalog(profile))
    check_version(AIO_ID, "1.0.1")
    check_version(FIRST, "1.0.1")
    origin = database_query(profile, "SELECT origin FROM installed WHERE addonID = ?", FIRST)
    if origin != [(FIRST,)]:
        raise RuntimeError(f"External repository has the wrong origin: {origin}")

    publish_stage(fixtures, 3)
    request_until("fixture-one was removed from AIO", lambda: repository_catalog(profile) == {AIO_ID, SECOND})
    check_version(AIO_ID, "1.0.1")
    check_version(FIRST, "1.0.1")


def install_repository(addon_id, version):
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
    check_version(addon_id, version)


def check_live_repositories(profile, fixtures):
    state = json.loads((fixtures / "stage-4/state.json").read_text(encoding="utf-8"))
    expected = {AIO_ID, *state["upstreams"]}
    publish_stage(fixtures, 4)
    request_until("the live selection appears in AIO", lambda: repository_catalog(profile) == expected)
    check_version(AIO_ID, state["version"])
    for addon_id, upstream in state["upstreams"].items():
        if addon_id != NETFLIX_ID:
            install_repository(addon_id, kodi_version(upstream["version"]))
            await_kodi(f"{addon_id} uses its own origin", lambda: database_query(
                profile, "SELECT origin FROM installed WHERE addonID = ?", addon_id) == [(addon_id,)])
    jellyfin = "repository.jellyfin.kodi"
    if jellyfin in state["upstreams"]:
        request_until("Kodi refreshed the installed Jellyfin repository",
                      lambda: "plugin.video.jellyfin" in repository_catalog(profile, jellyfin))


def start_player():
    if not listeners_closed():
        raise RuntimeError("Kodi smoke test ports are already in use")
    return subprocess.Popen(["kodi", "--windowing=x11", "--debug"], start_new_session=True)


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
        prepare_profile(profile, fixtures / "stage-0")
        server = subprocess.Popen([sys.executable, "-m", "tests.serve_kodi_fixture", directory,
                                   "--start-at-bootstrap", "--live-upstreams"])
        player = None

        def fixture_ready():
            if server.poll() is not None:
                raise RuntimeError(f"Fixture server exited with status {server.returncode}")
            return (fixtures / "stage").is_file()

        try:
            await_kodi("fixture and live snapshot ready", fixture_ready, timeout=120)
            player = start_player()
            await_kodi("Kodi JSON-RPC ready", lambda: rpc("JSONRPC.Ping") == "pong", timeout=60)
            install_bootstrap(profile)
            stop_player(player)
            simulate_enabling_auto_update(profile, AIO_ID)
            publish_stage(fixtures, 1)
            player = start_player()
            await_kodi("Kodi ready for the first update", lambda: rpc("JSONRPC.Ping") == "pong", timeout=60)
            install_first_repository(profile)
            stop_player(player)
            simulate_enabling_auto_update(profile, FIRST)
            publish_stage(fixtures, 2)
            player = start_player()
            await_kodi("Kodi ready for subsequent updates", lambda: rpc("JSONRPC.Ping") == "pong", timeout=60)
            check_catalog_changes(profile, fixtures)
            check_live_repositories(profile, fixtures)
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
