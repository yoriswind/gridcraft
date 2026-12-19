"""Observe per-window task-pane ownership through the ordinary authenticated CLI."""
from ctypes import POINTER, Structure, byref, create_unicode_buffer, sizeof, wintypes
from datetime import UTC, datetime
from pathlib import Path
import hashlib
import json
import math
import os
import secrets
import socket
import subprocess
import sys
import time


HEAD = "86c5d5dd9805f00576d4f7994fab8f9517a99546"
FONTS = "37827adc41fd165f9a9234ac40f94dbad353aa69"


def win32():
    from ctypes import WinDLL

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


def windows_app_windows(pid):
    from ctypes import WINFUNCTYPE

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


def app_windows(pid):
    if os.name == "nt":
        return windows_app_windows(pid)
    search = subprocess.run(
        ["xdotool", "search", "--onlyvisible", "--pid", str(pid)],
        capture_output=True, text=True, timeout=5,
    )
    if search.returncode == 1 and not search.stdout.strip() and not search.stderr.strip():
        return []
    search.check_returncode()
    windows = []
    for window in sorted(set(search.stdout.split())):
        title = command("xdotool", "getwindowname", window)
        bounds = dict(line.split("=", 1) for line in command(
            "xdotool", "getwindowgeometry", "--shell", window,
        ).splitlines())
        width, height = int(bounds["WIDTH"]), int(bounds["HEIGHT"])
        if title and width > 0 and height > 0:
            windows.append({"xid": window, "title": title, "size": [width, height]})
    return windows


def wait_for(probe, label, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(0.12)
    raise RuntimeError(f"Timed out waiting for {label}")


def observe(process, cli, port, env, report):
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
    final = control("document.inspect")
    for field in ("activeCell", "dirty", "selection", "undo", "redo"):
        assert field in before and final[field] == before[field], field
    if env.get("GRIDCRAFT_X11_FILE_DROP") == "1":
        from x11_drop import drop_workbook

        control("window.activate", {"window": second})
        probe("child Selection Pane before file drop", second, True)
        roots = {w["xid"] for w in report["initial_windows"]}
        children = {w["xid"] for w in report["two_windows"]} - roots
        assert len(children) == 1
        fixture, report["file_drop"] = drop_workbook(
            cli, Path(env["XDG_CONFIG_HOME"]), children.pop(),
        )

        def inspect_drop():
            ui = control("ui.inspect")
            if ui["activeWindow"] in expected:
                return None
            assert ui["activeWindow"] is not None and ui["taskPane"] is None, ui["taskPane"]
            doc = control("document.inspect")
            return ui if doc["path"] == str(fixture) else None

        opened = wait_for(inspect_drop, "workbook opened by native X11 file drop", 20)
        dropped_window = opened["activeWindow"]
        dropped_book = control("sheet.read", {"range": "A2"})
        assert dropped_book["values"] == [["GridCraft drop specimen"]], dropped_book
        report["file_drop"]["new_window"] = dropped_window
        report["file_drop"]["new_window_pane"] = opened["taskPane"]
        report["file_drop"]["cell_a2"] = dropped_book["values"][0][0]
        control("window.close", {"window": dropped_window})
        control("window.activate", {"window": second})
        probe("child Selection Pane after file drop", second, True)
    control("window.close", {"window": second})
    probe("first Watch Window after closing second", first, True)
    assert [w["window"] for w in control("window.list")] == [first]
    report["closed_windows"] = wait_for(
        lambda: (windows if len(windows := app_windows(process.pid)) == 1 else None),
        "one remaining native window",
    )
    control("app.quit")


def run(source, out):
    report = {"source": HEAD, "fonts": FONTS, "observed_at": datetime.now(UTC).isoformat()}
    try:
        if os.name != "nt":
            width, height = map(int, command("xdotool", "getdisplaygeometry").split())
            assert width > 0 and height > 0
            report["x11_desktop"] = {
                "size": [width, height],
                "window_manager": command("xprop", "-root", "_NET_SUPPORTING_WM_CHECK"),
                "wgpu_backend": os.environ.get("WGPU_BACKEND"),
            }
        assert command("git", "rev-parse", "HEAD", cwd=source) == HEAD
        assert command("git", "rev-parse", "HEAD", cwd=Path(os.environ["CRAFT_FONTS_DIR"])) == FONTS
        command("git", "diff", "--exit-code", cwd=source)
        report["source_tree"] = command("git", "rev-parse", "HEAD^{tree}", cwd=source)
        report["rustc"] = command("rustc", "--version")
        report["cargo_lock_sha256"] = hashlib.sha256((source / "Cargo.lock").read_bytes()).hexdigest()
        subprocess.run(["cargo", "build", "--locked", "-p", "gridcraft", "-p", "gridcraft-cli"], cwd=source, check=True)
        target = Path(os.environ["CARGO_TARGET_DIR"]) / "debug"
        suffix = ".exe" if os.name == "nt" else ""
        app, cli = target / f"gridcraft{suffix}", target / f"gridcraft-cli{suffix}"
        report["application_sha256"] = hashlib.sha256(app.read_bytes()).hexdigest()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        scratch = out.parent / "gridcraft-5277-session"
        scratch.mkdir()
        env = os.environ.copy()
        env["APPDATA"] = str(scratch)
        env["XDG_CONFIG_HOME"] = str(scratch)
        env["XDG_DATA_HOME"] = str(scratch)
        if os.name != "nt":
            runtime = scratch / "runtime"
            runtime.mkdir(mode=0o700)
            env["XDG_RUNTIME_DIR"] = str(runtime)
        env["GRIDCRAFT_CONTROL_TOKEN"] = secrets.token_hex(32)
        log_path = scratch / "app-stderr.log"
        with log_path.open("wb") as log:
            process = subprocess.Popen([app, "--sample", "sales", "--control", str(port),
                                        "--automation-read-root", scratch, "--automation-write-root", scratch],
                                       cwd=scratch, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                observe(process, cli, port, env, report)
                report["quit_exit"] = process.wait(timeout=12)
                assert report["quit_exit"] == 0
                report["status"] = "passed"
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
        desktop = "hosted Windows desktop" if os.name == "nt" else "hosted Linux X11 desktop (Xvfb)"
        report["scope"] = (
            f"Two native windows on the {desktop}, using authenticated Control. "
        )
        if "file_drop" in report:
            report["scope"] += (
                "A synthetic pointer gesture delivered an XLSX over native X11 drag-and-drop. "
            )
        report["scope"] += "Physical input devices and assistive technology are unexercised."
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = repr(exc)
        if "log_path" in locals() and log_path.exists():
            with log_path.open("rb") as log:
                log.seek(max(0, log_path.stat().st_size - 12_000))
                report["application_error_tail"] = log.read().decode("utf-8", "replace").replace(
                    env["GRIDCRAFT_CONTROL_TOKEN"], "[isolated test token]",
                )
        raise
    finally:
        name = "windows-pane.json" if os.name == "nt" else "x11-pane.json"
        (out / name).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    out = Path(sys.argv[2])
    if sys.argv[1] == "desktop":
        out.mkdir(parents=True, exist_ok=True)
        desk = visible_desktop()
        (out / "desktop.json").write_text(json.dumps(desk, indent=2) + "\n", encoding="utf-8")
        assert desk["session"] != 0 and desk["visible"] and desk["width"] > 0 and desk["height"] > 0, desk
    else:
        run(Path(sys.argv[3]), out)
