"""Exercise the published Custom Sort dialog through the Linux desktop."""

import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time

import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi, GLib  # noqa: E402


SOURCE = "05c82f646c422e853d9dc39cf471ab44517646d9"
TREE = "3f196f98432c738013df846252a5de8d53b56ab9"
VALUES = [["Month", "Revenue", "Outside"], ["Mar", 30, "mar"], ["Jan", 10, "jan"], ["Feb", 20, "feb"]]


def wait_for(observe, description, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if (result := observe()) is not None:
            return result
        time.sleep(0.15)
    raise RuntimeError(f"Timed out waiting for {description}")


def children(node):
    for index in range(node.get_child_count()):
        if child := node.get_child_at_index(index):
            yield child


def named_buttons(pid):
    for application in children(Atspi.get_desktop(0)):
        if application.get_process_id() != pid:
            continue
        stack = list(children(application))
        names = []
        for _ in range(3000):
            if not stack:
                return names
            node = stack.pop()
            if node.get_role() == Atspi.Role.PUSH_BUTTON and node.get_state_set().contains(Atspi.StateType.SHOWING):
                names.append(node.get_name().strip())
            stack.extend(children(node))
        raise RuntimeError("AT-SPI tree exceeded the fixture bound")
    return None


def dialog_buttons(pid, open_):
    try:
        names = named_buttons(pid)
    except GLib.Error:
        return None
    if names is None:
        return None
    counts = {key: names.count(key) for key in ("OK", "Cancel")}
    expected = 1 if open_ else 0
    return counts if all(value == expected for value in counts.values()) else None


def exercise(binaries, directory, report):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    env = {**os.environ, "GRIDCRAFT_CONTROL_TOKEN": secrets.token_hex(32)}
    with (directory / "app.log").open("wb") as output, subprocess.Popen(
        [binaries / "gridcraft", "--control", str(port), "--automation-read-root", directory,
         "--automation-write-root", directory],
        cwd=directory, env=env, stdout=output, stderr=subprocess.STDOUT,
    ) as app:
        try:
            def control(method, params=None, optional=False):
                result = subprocess.run(
                    [binaries / "gridcraft-cli", "send", str(port), method, json.dumps(params or {})],
                    env=env, capture_output=True, text=True, timeout=8,
                )
                if result.returncode:
                    if optional:
                        return None
                    raise RuntimeError(f"{method} failed with exit {result.returncode}")
                return json.loads(result.stdout)

            def engine(command, **params):
                return control("engine.execute", {"command": command, "params": params})

            def read_values():
                return control("sheet.read", {"range": "A1:C4"})["values"]

            def open_sort():
                engine("selection.set", range="1:4", active="A1")
                engine("data.sort")
                assert control("ui.inspect")["dialog"]["name"] == "sort"
                return wait_for(lambda: dialog_buttons(app.pid, True), "one visible named OK and Cancel button")

            def press(key):
                active = subprocess.check_output(["xdotool", "getactivewindow"], text=True, timeout=6).strip()
                assert active == xid[0], "Keyboard input would reach a different X11 window"
                subprocess.run(["xdotool", "key", "--clearmodifiers", key], timeout=6, check=True)
                wait_for(lambda: True if control("ui.inspect")["dialog"] is None else None,
                         f"Custom Sort closing on {key}")
                wait_for(lambda: dialog_buttons(app.pid, False), "Custom Sort buttons leaving the tree")

            wait_for(lambda: control("ui.inspect", optional=True), "running GridCraft", seconds=40)
            xid = subprocess.check_output(
                ["xdotool", "search", "--onlyvisible", "--pid", str(app.pid)], text=True, timeout=6,
            ).split()
            assert len(xid) == 1, "Expected one visible GridCraft window"
            subprocess.run(["xdotool", "windowactivate", "--sync", xid[0]], timeout=6, check=True)

            engine("range.setValues", range="A1", values=VALUES)
            engine("insert.table", range="A1:B4", header=True)
            assert read_values() == VALUES
            report["cancel_dialog_buttons"] = open_sort()
            press("Escape")
            assert read_values() == VALUES, "Escape changed worksheet values"
            report["escape_preserved_values"] = True

            report["whole_row_dialog_buttons"] = open_sort()
            control("ui.dialog.set", {"field": "range", "value": "Sheet1!A1:C4,A1:B4"})
            press("Return")
            whole_rows = read_values()
            assert whole_rows == [VALUES[0], VALUES[3], VALUES[2], VALUES[1]], whole_rows
            report["enter_whole_row_values"] = whole_rows

            engine("range.setValues", range="A1", values=VALUES)
            report["partial_dialog_buttons"] = open_sort()
            control("ui.dialog.set", {"field": "range", "value": "A1:A4"})
            press("Return")
            partial = read_values()
            assert partial == [VALUES[0], ["Feb", 30, "mar"], VALUES[2], ["Mar", 20, "feb"]], partial
            report["enter_partial_range_values"] = partial
        finally:
            if app.poll() is None:
                app.terminate()
                try:
                    app.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    app.kill()
                    app.wait(timeout=6)


def main():
    binaries, directory = (Path(arg).resolve() for arg in sys.argv[1:])
    directory.mkdir(parents=True, exist_ok=True)
    report = {"status": "failed", "source": SOURCE, "tree": TREE, "platform": "Linux X11 AT-SPI"}
    try:
        exercise(binaries, directory, report)
        report["status"] = "passed"
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        (directory / "sort-accessibility.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
