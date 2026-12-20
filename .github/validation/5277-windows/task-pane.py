"""Observe task-pane ownership through authenticated Control and Windows UI Automation."""
from ctypes import POINTER, Structure, WINFUNCTYPE, WinDLL, byref, create_unicode_buffer, sizeof, wintypes
from datetime import UTC, datetime
from pathlib import Path
import hashlib
import json
import math
import os
import re
import secrets
import socket
import subprocess
import sys
import time


FONTS = "37827adc41fd165f9a9234ac40f94dbad353aa69"


def win32():
    user = WinDLL("user32", use_last_error=True)
    kernel = WinDLL("kernel32", use_last_error=True)
    user.GetProcessWindowStation.restype = wintypes.HANDLE
    user.GetUserObjectInformationW.argtypes = (
        wintypes.HANDLE, wintypes.INT, wintypes.LPVOID, wintypes.DWORD, POINTER(wintypes.DWORD),
    )
    user.GetForegroundWindow.restype = wintypes.HWND
    user.GetWindowThreadProcessId.argtypes = (wintypes.HWND, POINTER(wintypes.DWORD))
    user.GetWindowRect.argtypes = (wintypes.HWND, POINTER(wintypes.RECT))
    user.GetWindowTextW.argtypes = (wintypes.HWND, wintypes.LPWSTR, wintypes.INT)
    user.IsWindowVisible.argtypes = (wintypes.HWND,)
    kernel.ProcessIdToSessionId.argtypes = (wintypes.DWORD, POINTER(wintypes.DWORD))
    return user, kernel


def visible_desktop():
    user, kernel = win32()

    class Flags(Structure):
        _fields_ = [("inherit", wintypes.BOOL), ("reserved", wintypes.BOOL), ("flags", wintypes.DWORD)]

    flags, needed, session = Flags(), wintypes.DWORD(), wintypes.DWORD()
    station = user.GetProcessWindowStation()
    readable = bool(station and user.GetUserObjectInformationW(station, 1, byref(flags), sizeof(flags), byref(needed)))
    assert kernel.ProcessIdToSessionId(os.getpid(), byref(session)), "Unable to identify the runner session"
    return {"session": session.value, "visible": readable and bool(flags.flags & 1),
            "width": user.GetSystemMetrics(0), "height": user.GetSystemMetrics(1)}


def app_windows(pid):
    user, _ = win32()
    callback = WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user.EnumWindows.argtypes = (callback, wintypes.LPARAM)
    windows = []
    foreground = user.GetForegroundWindow()

    @callback
    def visit(handle, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(handle, byref(owner))
        if owner.value == pid and user.IsWindowVisible(handle):
            rect = wintypes.RECT()
            if user.GetWindowRect(handle, byref(rect)) and rect.right > rect.left and rect.bottom > rect.top:
                title = create_unicode_buffer(256)
                user.GetWindowTextW(handle, title, len(title))
                windows.append({"hwnd": hex(handle), "title": title.value, "foreground": handle == foreground,
                                "size": [rect.right - rect.left, rect.bottom - rect.top]})
        return True

    assert user.EnumWindows(visit, 0), "EnumWindows failed"
    return sorted(windows, key=lambda w: w["hwnd"])


def command(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, encoding="utf-8").stdout.strip()


def wait_for(probe, label, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(0.12)
    raise RuntimeError(f"Timed out waiting for {label}")


def uia_readback(app, pid, hwnd, heading, invoke=False):
    script = Path(__file__).with_name("pane-uia.ps1").resolve()
    args = ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive", "-Mta", "-File", str(script),
            "-Hwnd", str(int(hwnd, 16)), "-ExpectedPid", str(pid), "-ExpectedExecutable", str(app),
            "-HeadingName", heading]
    if invoke:
        args.append("-InvokeClose")
    result = subprocess.run(args, capture_output=True, encoding="utf-8", timeout=12)
    if result.returncode:
        raise RuntimeError(f"UIA failed for {heading}: {result.stderr.strip()[-1600:]}")
    observation = json.loads(result.stdout)
    assert (observation["hwnd"], observation["process_id"], observation["heading"]) == (hwnd, pid, heading)
    return observation


def observe_uia(app, pid, control, probe, first, second, report):
    watched = {w["hwnd"] for w in report["initial_windows"]}
    opened = {w["hwnd"] for w in report["two_windows"]}
    assert len(watched) == 1 and len(opened) == 2 and watched < opened, (watched, opened)
    first_hwnd, = watched
    second_hwnd, = opened - watched
    observations = report.setdefault("uia", {})

    def inspect(control_window, hwnd, heading, key):
        control("window.activate", {"window": control_window})
        probe(f"active pane before UIA reads {heading}", control_window, True)

        def ready():
            found = uia_readback(app, pid, hwnd, heading)
            observations[key] = found
            return found if found["visible_header_close_count"] == 1 else None

        wait_for(ready, f"one UIA Close control in {heading}", 20)

    inspect(first, first_hwnd, "Watch Window", "watch_before")
    inspect(second, second_hwnd, "Selection", "selection_before")
    action = uia_readback(app, pid, second_hwnd, "Selection", invoke=True)
    observations["selection_action"] = action
    assert action["action"] == "Invoke"

    def closed():
        state = control("ui.inspect")
        return state if state["activeWindow"] == second and state["taskPane"] is None else None

    closed_state = wait_for(closed, "only the Selection pane to close after UIA Invoke")
    observations["selection_after"] = {"window": closed_state["activeWindow"], "task_pane": closed_state["taskPane"]}
    assert {window["window"] for window in control("window.list")} == {first, second}
    assert {window["hwnd"] for window in app_windows(pid)} == opened
    inspect(first, first_hwnd, "Watch Window", "watch_after")


def observe(process, app, cli, port, env, report):
    def control(method, params=None, wait=False):
        if process.poll() is not None:
            raise RuntimeError(f"GridCraft exited before {method} with code {process.returncode}")
        call = subprocess.run([cli, "send", str(port), method, json.dumps(params or {}, separators=(",", ":"))],
                              env=env, capture_output=True, encoding="utf-8", timeout=8)
        if call.returncode:
            if wait:
                return None
            error = call.stderr.strip().replace(env["GRIDCRAFT_CONTROL_TOKEN"], "[isolated test token]")
            raise RuntimeError(f"{method}: {error}")
        return json.loads(call.stdout)

    initial = wait_for(lambda: control("ui.inspect", wait=True), "initial Control response", 50)
    assert initial["activeWindow"] is not None and "taskPane" in initial
    report["initial_windows"] = wait_for(lambda: app_windows(process.pid), "first visible native window")
    before = control("document.inspect")
    first = initial["activeWindow"]
    expected = {first: "watch"}
    report["controls"] = []

    def probe(label, target, check):
        def read():
            state = control("ui.inspect")
            window = state["activeWindow"]
            pane = state["taskPane"]
            report["controls"].append({"phase": label, "active": window, "task_pane": pane})
            if check and pane is not None:
                assert window in expected and pane["id"] == expected[window], (label, window, pane)
                assert math.isfinite(pane["width"]) and pane["width"] > 0
            if window == target and pane is not None and pane["id"] == expected[target]:
                return pane
            return None
        return wait_for(read, label)

    control("ui.dialog", {"name": "watch"})
    report["watch"] = probe("first Watch Window", first, True)
    new = control("engine.execute", {"command": "view.newWindow", "params": {}})
    second = new["window"]
    assert first != second
    expected[second] = "selection"
    report["two_windows"] = wait_for(
        lambda: (windows if len(windows := app_windows(process.pid)) >= 2 else None),
        "two visible native windows", 25,
    )
    windows = control("window.list")
    assert len(windows) == 2 and {w["window"] for w in windows} == set(expected)
    assert len({w["doc"] for w in windows}) == 1
    assert control("ui.inspect")["activeWindow"] == second
    assert control("ui.inspect")["taskPane"] is None, "A fresh window returned the first window's pane"
    control("ui.dialog", {"name": "selectionPane"})
    report["selection"] = probe("second Selection Pane", second, True)
    for target in (first, second, first, second, first):
        control("window.activate", {"window": target})
        probe(f"switch to window {target}", target, True)
    observe_uia(app, process.pid, control, probe, first, second, report)
    final = control("document.inspect")
    for field in ("activeCell", "dirty", "selection", "undo", "redo"):
        assert field in before and final[field] == before[field], field
    control("window.close", {"window": second})
    probe("first Watch Window after closing second", first, True)
    assert [w["window"] for w in control("window.list")] == [first]
    report["closed_windows"] = wait_for(
        lambda: (windows if len(windows := app_windows(process.pid)) == 1 else None),
        "one remaining native window",
    )
    control("app.quit")


def run(source, out):
    out.mkdir(parents=True, exist_ok=True)
    report = {"scope": "Two native Windows windows on an isolated hosted desktop. Checked authenticated Control and Windows UI Automation. Physical input devices and screen readers were outside this probe.",
              "fonts": FONTS, "observed_at": datetime.now(UTC).isoformat()}
    try:
        head = os.environ["GRIDCRAFT_WINDOWS_SOURCE_SHA"]
        tree = os.environ["GRIDCRAFT_WINDOWS_SOURCE_TREE"]
        assert all(re.fullmatch(r"[0-9a-f]{40}", value) for value in (head, tree))
        assert command("git", "rev-parse", "HEAD", cwd=source) == head
        assert command("git", "rev-parse", "HEAD^{tree}", cwd=source) == tree
        report.update(source=head, source_tree=tree)
        assert command("git", "rev-parse", "HEAD", cwd=Path(os.environ["CRAFT_FONTS_DIR"])) == FONTS
        assert not command("git", "status", "--porcelain", cwd=source), "The source checkout is not clean"
        report["rustc"] = command("rustc", "--version")
        report["cargo_lock_sha256"] = hashlib.sha256((source / "Cargo.lock").read_bytes()).hexdigest()
        subprocess.run(["cargo", "build", "--locked", "-p", "gridcraft", "-p", "gridcraft-cli"],
                       cwd=source, check=True, timeout=38 * 60)
        target = Path(os.environ["CARGO_TARGET_DIR"]).resolve() / "debug"
        app, cli = target / "gridcraft.exe", target / "gridcraft-cli.exe"
        report["application_sha256"] = hashlib.sha256(app.read_bytes()).hexdigest()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        scratch = out.parent / "gridcraft-5277-session"
        scratch.mkdir()
        env = os.environ.copy()
        env["APPDATA"] = str(scratch)
        env["GRIDCRAFT_CONTROL_TOKEN"] = secrets.token_hex(32)
        with (scratch / "app-stderr.log").open("wb") as log:
            process = subprocess.Popen([app, "--sample", "sales", "--control", str(port),
                                        "--automation-read-root", scratch, "--automation-write-root", scratch],
                                       cwd=scratch, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                observe(process, app, cli, port, env, report)
                report["quit_exit"] = process.wait(timeout=12)
                assert report["quit_exit"] == 0
                report["status"] = "passed"
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = repr(exc)
        raise
    finally:
        (out / "windows-pane.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = Path(sys.argv[2])
    if sys.argv[1] == "desktop":
        out.mkdir(parents=True, exist_ok=True)
        desk = visible_desktop()
        (out / "desktop.json").write_text(json.dumps(desk, indent=2) + "\n", encoding="utf-8")
        assert desk["session"] != 0 and desk["visible"] and desk["width"] > 0 and desk["height"] > 0, desk
    else:
        run(Path(sys.argv[3]), out)
