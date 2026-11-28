"""Exercise Kodi's ZIP installer and updater under Xvfb on a fresh runner."""

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.error import URLError
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from tools.build import AIO_ID, BOOTSTRAP_NAME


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


def select_zip_item(label):
    labels = [f"Container(450).ListItemAbsolute({i}).Label" for i in range(16)]

    def find():
        values = rpc("XBMC.GetInfoLabels", labels=labels) or {}
        return next(((i,) for i, item in enumerate(labels) if values.get(item) == label), None)

    index, = await_kodi(f"ZIP dialog item {label}", find)
    kodi_action(f"SetFocus(450,{index},absolute)")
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
    databases = sorted((profile / "userdata" / "Database").glob("Addons*.db"))
    if not databases:
        return []
    with sqlite3.connect(f"{databases[-1].as_uri()}?mode=ro", uri=True) as connection:
        return connection.execute(sql, parameters).fetchall()


def aio_catalog(profile):
    return {row[0] for row in database_query(profile, """
        SELECT addons.addonID FROM addons
        JOIN addonlinkrepo ON addons.id = addonlinkrepo.idAddon
        JOIN repo ON repo.id = addonlinkrepo.idRepo
        WHERE repo.addonID = ?
    """, AIO_ID)}


def run_smoke(profile, fixtures):
    kodi_action("InstallFromZip")
    select_zip_item(SOURCE_NAME)
    select_zip_item(BOOTSTRAP_NAME)
    check_version(AIO_ID, "0.0.1")
    await_kodi("bootstrap origin recorded", lambda: database_query(
        profile, "SELECT origin FROM installed WHERE addonID = ?", AIO_ID) == [(AIO_ID,)])
    await_kodi("bootstrap catalog refresh completed", lambda: database_query(
        profile, "SELECT checksum FROM repo WHERE addonID = ? AND checksum <> ''", AIO_ID))

    def update(stage):
        (fixtures / "stage").write_text(f"{stage}\n", encoding="ascii")
        kodi_action("UpdateAddonRepos")

    update(1)
    check_version(AIO_ID, "1.0.0")
    await_kodi("fixture-one appears in AIO", lambda: FIRST in aio_catalog(profile))
    kodi_action(f"InstallAddon({FIRST})")
    await_kodi("installation confirmation", lambda: rpc("XBMC.GetInfoBooleans", booleans=["Window.IsActive(yesnodialog)"])
               == {"Window.IsActive(yesnodialog)": True})
    kodi_action("SendClick(11)")
    check_version(FIRST, "1.0.0")

    update(2)
    check_version(AIO_ID, "1.0.1")
    check_version(FIRST, "1.0.1")
    await_kodi("fixture-two appears in AIO", lambda: SECOND in aio_catalog(profile))
    origin = database_query(profile, "SELECT origin FROM installed WHERE addonID = ?", FIRST)
    if origin != [(FIRST,)]:
        raise RuntimeError(f"External repository has the wrong origin: {origin}")

    update(3)
    await_kodi("fixture-one was removed from AIO", lambda: aio_catalog(profile) == {AIO_ID, SECOND})
    check_version(AIO_ID, "1.0.1")
    check_version(FIRST, "1.0.1")


def main():
    profile = Path.home() / ".kodi"
    with tempfile.TemporaryDirectory(prefix="dmnc-kodi-smoke-") as directory:
        fixtures = Path(directory)
        prepare_profile(profile, fixtures / "stage-0")
        server = subprocess.Popen([sys.executable, "-m", "tests.serve_kodi_fixture", directory, "--start-at-bootstrap"])
        player = None
        try:
            await_kodi("fixture ready", lambda: (fixtures / "stage").is_file())
            player = subprocess.Popen(["kodi", "--windowing=x11", "--debug"])
            await_kodi("Kodi JSON-RPC ready", lambda: rpc("JSONRPC.Ping") == "pong", timeout=60)
            run_smoke(profile, fixtures)
        except RuntimeError:
            for table in ("installed", "repo", "update_rules"):
                print(table, database_query(profile, f"SELECT * FROM {table} WHERE addonID LIKE ?",
                                            "repository.dmnc.%"), flush=True)
            raise
        finally:
            server.terminate()
            server.wait(timeout=5)
            if player is not None and player.poll() is None:
                kodi_action("Quit")
                try:
                    player.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    player.kill()
                    player.wait()


if __name__ == "__main__":
    main()
