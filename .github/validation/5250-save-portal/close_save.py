"""Measure an existing close-save flow on an isolated Linux desktop."""

import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
import zipfile

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, Gio, GLib


SOURCE = "57a8ed9302a864255f2528460981bcae39b51541"
TREE = "71f407abe362cc1e2e832a91b880cb79d133a175"


def command(*args):
    return subprocess.check_output(args, text=True, timeout=9).strip()


def wait_for(observe, description, seconds=23):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = observe()
        if result is not None:
            return result
        time.sleep(0.15)
    raise RuntimeError(f"Timed out waiting for {description}")


def children(node):
    for index in range(node.get_child_count()):
        if child := node.get_child_at_index(index):
            yield child


def window_nodes(pid):
    for app in children(Atspi.get_desktop(0)):
        try:
            matches = app.get_process_id() == pid
        except GLib.Error:
            continue
        if not matches:
            continue
        stack = list(children(app))
        visited = 0
        while stack:
            node = stack.pop()
            visited += 1
            assert visited <= 3000, "The accessibility tree for this window exceeded the fixture bound"
            yield node
            stack.extend(children(node))


def button(pid, name):
    matches = [node for node in window_nodes(pid)
               if node.get_role() == Atspi.Role.PUSH_BUTTON and node.get_name() == name
               and node.get_state_set().contains(Atspi.StateType.SHOWING)]
    assert len(matches) <= 1, name
    return matches[0] if matches else None


def invoke(node):
    action = node.get_action_iface()
    assert action is not None
    names = [action.get_action_name(index) for index in range(action.get_n_actions())]
    eligible = [index for index, name in enumerate(names) if name.lower() in {"click", "activate", "press"}]
    assert len(eligible) == 1 and action.do_action(eligible[0]), names
    return names[eligible[0]]


def active_portal():
    try:
        xid = command("xdotool", "getactivewindow")
        pid = int(command("xdotool", "getwindowpid", xid))
        backend = Path(f"/proc/{pid}/exe").resolve(strict=True).name
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    return (xid, pid) if backend == "xdg-desktop-portal-gtk" else None


def portal_filename(portal_pid, expected):
    for node in window_nodes(portal_pid):
        if not node.get_state_set().contains(Atspi.StateType.EDITABLE):
            continue
        if node.get_text_iface() is not None and Atspi.Text.get_text(node, 0, -1) == expected:
            return node
    return None


def choose_save_destination(portal_pid, suggested, target):
    entry = wait_for(lambda: portal_filename(portal_pid, suggested), "the portal's suggested filename")
    assert entry.get_editable_text_iface() is not None, "The portal filename does not expose EditableText"
    assert Atspi.EditableText.set_text_contents(entry, str(target)), "The portal rejected the text edit"
    assert Atspi.Text.get_text(entry, 0, -1) == str(target), "The filename entry did not retain the exact target"
    save = wait_for(lambda: button(portal_pid, "Save"), "the portal Save action")
    return invoke(save)


def portal_control_client(receipt):
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    service = "org.freedesktop.portal.Desktop"
    desktop = "/org/freedesktop/portal/desktop"
    sender = bus.get_unique_name().removeprefix(":").replace(".", "_")
    token = "gridcraft5250_" + secrets.token_hex(8)
    handle = f"{desktop}/request/{sender}/{token}"
    loop = GLib.MainLoop()
    replies = []

    def on_response(connection, name, object_path, interface_name, signal_name, parameters, *_data):
        replies.append(parameters.unpack())
        loop.quit()

    bus.signal_subscribe(service, "org.freedesktop.portal.Request", "Response", handle, None,
                         Gio.DBusSignalFlags.NONE, on_response)
    options = {"handle_token": GLib.Variant("s", token),
               "current_name": GLib.Variant("s", "portal-control.xlsx")}
    args = GLib.Variant("(ssa{sv})", ("", "GridCraft portal destination control", options))
    actual, = bus.call_sync(service, desktop, "org.freedesktop.portal.FileChooser", "SaveFile", args,
                            GLib.VariantType.new("(o)"), Gio.DBusCallFlags.NONE, 8000, None).unpack()
    assert actual == handle, "Unexpected portal response path"
    GLib.timeout_add_seconds(28, loop.quit)
    loop.run()
    assert len(replies) == 1, "The native portal did not return a response"
    code, results = replies[0]
    receipt.write_text(json.dumps({"response": code, "uris": results.get("uris", [])}), encoding="utf-8")


def verify_portal_destination(proof):
    proof.mkdir(parents=True, exist_ok=True)
    target = proof / "portal-control-selected.xlsx"
    receipt = proof / "portal-control-response.json"
    result = proof / "portal-preflight.json"
    observation = {"status": "failed"}
    try:
        with subprocess.Popen([sys.executable, __file__, "--portal-control-client", receipt]) as client:
            try:
                _, portal_pid = wait_for(active_portal, "the real GTK chooser for the control request")
                observation["save_action"] = choose_save_destination(portal_pid, "portal-control.xlsx", target)
                assert client.wait(timeout=12) == 0, "Portal control client failed"
            finally:
                if client.poll() is None:
                    client.terminate()
        response = json.loads(receipt.read_bytes())
        observation["response_code"] = response["response"]
        observation["exact_uri_returned"] = response["uris"] == [target.as_uri()]
        assert observation["response_code"] == 0 and observation["exact_uri_returned"], response
        observation["status"] = "passed"
    except Exception as error:
        observation["error"] = str(error)
        raise
    finally:
        result.write_text(json.dumps(observation, indent=2) + "\n", encoding="utf-8")


def workbook_b2(path):
    with zipfile.ZipFile(path) as workbook:
        sheet = ET.fromstring(workbook.read("xl/worksheets/sheet1.xml"))
    return sheet.findtext(".//{*}c[@r='B2']/{*}v")


def exercise(app, cli, directory, report):
    original = directory / "survey.csv"
    original_bytes = b"name,value\nsample,7\n"
    original.write_bytes(original_bytes)
    output = directory / "survey.xlsx"
    report["original_sha256"] = hashlib.sha256(original_bytes).hexdigest()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = {**os.environ, "GRIDCRAFT_CONTROL_TOKEN": secrets.token_hex(32)}
    report["application_sha256"] = hashlib.sha256(app.read_bytes()).hexdigest()
    with (directory / "app.log").open("wb") as output_log, subprocess.Popen(
        [app, "--control", str(port), "--automation-read-root", directory,
         "--automation-write-root", directory, "--", original], cwd=directory,
        env=env, stdout=output_log, stderr=subprocess.STDOUT,
    ) as process:
        try:
            def control(method, params=None, optional=False):
                result = subprocess.run([cli, "send", str(port), method, json.dumps(params or {})],
                                        env=env, capture_output=True, text=True, timeout=8)
                if optional and result.returncode:
                    return None
                if result.returncode:
                    raise RuntimeError(f"{method} failed with code {result.returncode}")
                return json.loads(result.stdout)

            def opened():
                state = control("document.inspect", optional=True)
                return state if state and state.get("path") == str(original) else None

            wait_for(opened, "the imported CSV as the active document", seconds=50)
            windows = control("window.list")
            assert len(windows) == 1, windows
            original_doc = windows[0]["doc"]
            xid = command("xdotool", "search", "--onlyvisible", "--pid", str(process.pid)).splitlines()[0]
            control("engine.execute", {"command": "cell.set", "params": {"cell": "B2", "input": "731520"}})
            assert control("document.inspect")["dirty"] is True
            assert control("sheet.read", {"range": "B2"})["values"] == [[731520]]

            def request_save():
                command("xdotool", "windowactivate", "--sync", xid)
                command("xdotool", "key", "--clearmodifiers", "Alt+F4")
                save = wait_for(lambda: button(process.pid, "Save"), "GridCraft's Save Changes button")
                return invoke(save)

            report["save_prompt_action"] = request_save()
            _, first_pid = wait_for(active_portal, "the GTK desktop file chooser")
            report["portal_backend"] = "xdg-desktop-portal-gtk"
            entry = wait_for(lambda: portal_filename(first_pid, "survey.xlsx"), "the .xlsx filename in the portal")
            report["suggested_name"] = Atspi.Text.get_text(entry, 0, -1)
            cancel = wait_for(lambda: button(first_pid, "Cancel"), "the portal Cancel action")
            report["portal_cancel_action"] = invoke(cancel)

            def still_dirty():
                doc = control("document.inspect", optional=True)
                return doc if doc and doc.get("path") == str(original) and doc.get("dirty") else None

            wait_for(still_dirty, "the original unsaved edit after cancel")
            assert original.read_bytes() == original_bytes and not output.exists()
            report["cancel_preserved_original"] = True
            assert control("sheet.read", {"range": "B2"})["values"] == [[731520]]

            report["second_save_prompt_action"] = request_save()
            _, second_pid = wait_for(active_portal, "the second GTK desktop file chooser")
            report["portal_save_action"] = choose_save_destination(second_pid, "survey.xlsx", output)
            try:
                wait_for(lambda: True if output.is_file() and zipfile.is_zipfile(output) else None,
                         "the workbook saved through the desktop picker")
            except RuntimeError:
                report["output_exists"] = output.exists()
                report["portal_remained_active"] = active_portal() is not None
                report["original_unchanged"] = original.read_bytes() == original_bytes
                raise
            report["saved_workbook_b2"] = workbook_b2(output)
            assert report["saved_workbook_b2"] == "731520"
            assert original.read_bytes() == original_bytes

            def original_closed():
                if process.poll() == 0:
                    return "app exited cleanly"
                rows = control("window.list", optional=True)
                if rows is not None and all(row["doc"] != original_doc for row in rows):
                    return "original document closed"
                return None

            report["close_result"] = wait_for(original_closed, "the original workbook closing after save")
            report["original_after_sha256"] = hashlib.sha256(original.read_bytes()).hexdigest()
            report["saved_workbook_sha256"] = hashlib.sha256(output.read_bytes()).hexdigest()
            report["status"] = "passed"
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    if sys.argv[1] == "--portal-control-client":
        portal_control_client(Path(sys.argv[2]))
        sys.exit(0)
    Atspi.init()
    Atspi.set_timeout(1600, 6000)
    if sys.argv[1] == "--verify-portal-destination":
        verify_portal_destination(Path(sys.argv[2]))
        sys.exit(0)
    binaries, proof = map(Path, sys.argv[1:])
    proof.mkdir(parents=True, exist_ok=True)
    runtime = proof / "session"
    runtime.mkdir()
    observation = {"source": SOURCE, "source_tree": TREE,
                   "scope": "Isolated Linux X11 desktop, GridCraft Save through AT-SPI and the real GTK file portal."}
    try:
        exercise(binaries / "gridcraft", binaries / "gridcraft-cli", runtime, observation)
    except Exception as error:
        observation.update(status="failed", error=str(error))
        raise
    finally:
        (proof / "close-save.json").write_text(json.dumps(observation, indent=2) + "\n", encoding="utf-8")
