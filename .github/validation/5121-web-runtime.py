"""Exercise the published artifact in Chromium without claiming a physical IME trial."""
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.error import URLError
from urllib.request import Request, urlopen
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time


class LoopbackFiles(SimpleHTTPRequestHandler):
    def log_message(self, *_):
        pass


def wait_for(probe, label, seconds=20):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            result = probe()
        except (URLError, TimeoutError):
            result = None
        if result:
            return result
        time.sleep(0.1)
    raise RuntimeError(f"Timed out waiting for {label}")


def webdriver(method, path, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    request = Request(f"http://127.0.0.1:9515{path}", data, method=method)
    request.add_header("Content-Type", "application/json; charset=utf-8")
    with urlopen(request, timeout=15) as response:
        return json.load(response)["value"]


def controls(server_port, report):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        raise RuntimeError("The hosted runner has no supported Chromium binary")
    session = webdriver("POST", "/session", {"capabilities": {"alwaysMatch": {
        "browserName": "chrome",
        "goog:chromeOptions": {"binary": chrome, "args": [
            "--ozone-platform=x11", "--window-size=1120,980", "--enable-unsafe-swiftshader",
            "--disable-background-networking", "--disable-sync", "--no-first-run",
        ]},
    }}})
    base = f"/session/{session['sessionId']}"
    report["chromium"] = session["capabilities"]["browserVersion"]

    def cdp(command, **params):
        return webdriver("POST", base + "/goog/cdp/execute", {"cmd": command, "params": params})

    def evaluate(expression):
        result = cdp("Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True)
        if "exceptionDetails" in result:
            raise RuntimeError(result["exceptionDetails"])
        return result["result"].get("value")

    def snapshot(name):
        result = evaluate(f"(window.gridcraftImeEvidence.snapshot({json.dumps(name)}), window.gridcraftImeEvidence.read())")
        result.update(evaluate("({fine: matchMedia('(pointer: fine)').matches, hover: matchMedia('(hover: hover)').matches})"))
        report["states"][name] = result
        return result

    def wait_element(tag, phase):
        wait_for(lambda: evaluate(f"document.activeElement?.tagName === '{tag}'"), phase)
        return snapshot(phase)

    def send_pointer(x, y, touch):
        if touch:
            cdp("Input.dispatchTouchEvent", type="touchStart", touchPoints=[{"x": x, "y": y}])
            time.sleep(0.035)
            cdp("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
        else:
            for kind in ("mousePressed", "mouseReleased"):
                cdp("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)

    def send_key(name, code):
        for kind in ("keyDown", "keyUp"):
            cdp("Input.dispatchKeyEvent", type=kind, key=name, code=name, windowsVirtualKeyCode=code)

    def cell():
        return evaluate("window.gridcraft.docInspect().then(v => v.activeCell)")

    def run(coarse):
        mode = "coarse" if coarse else "fine"
        cdp("Emulation.setDeviceMetricsOverride", width=1024, height=768, deviceScaleFactor=1, mobile=coarse)
        cdp("Emulation.setTouchEmulationEnabled", enabled=coarse, maxTouchPoints=1)
        cdp("Page.navigate", url=f"http://127.0.0.1:{server_port}/index.html?webgl&profile={mode}")
        wait_for(
            lambda: evaluate("Boolean(window.gridcraftImeEvidence && typeof window.gridcraft?.execute === 'function' && !document.getElementById('gridcraft_loading'))"),
            f"{mode} startup", 50,
        )
        start = snapshot(f"{mode} startup")
        assert (start["coarse"], start["noHover"], start["fine"], start["hover"]) == (
            coarse, coarse, not coarse, not coarse
        ), start
        assert start["events"][0]["label"] == "before app startup", start
        if coarse:
            wait_element("CANVAS", "coarse startup settled")
        x, y, _, _ = wait_for(lambda: evaluate("window.gridcraft.uiInspect().then(v => v.grid)"), f"{mode} grid bounds")
        previous = cell()
        x, y = x + 93, y + 32
        send_pointer(x, y, coarse)
        selected = wait_for(lambda: (now if (now := cell()) != previous else None), f"{mode} passive selection")
        expected_surface = "CANVAS" if coarse else "INPUT"
        wait_element(expected_surface, f"{mode} selected cell focus")
        assert evaluate("window.gridcraft.uiInspect().then(v => v.editor === null)"), "Passive selection opened the cell editor"
        report["selections"][mode] = selected
        if not coarse:
            return
        send_key("F2", 113)
        wait_element("INPUT", "coarse explicit F2 editor")
        assert evaluate("window.gridcraft.uiInspect().then(v => v.editor?.cell)") == selected
        text = "EDIT5097"
        cdp("Input.insertText", text=text)
        wait_for(lambda: evaluate(f"window.gridcraft.uiInspect().then(v => v.editor?.text === '{text}')"), "explicit editor draft")
        send_key("Enter", 13)
        verify = "window.gridcraft.execute('cell.get', {cell: " + json.dumps(selected) + "}).then(v => v.input)"
        wait_for(lambda: evaluate(verify) == text, "explicit editor commit")
        report["committed"] = {"cell": selected, "text": text}
        snapshot("coarse explicit edit committed")

    try:
        observer = Path(__file__).with_name("5121-web-ime-event-observer.js").read_text(encoding="utf-8")
        cdp("Page.addScriptToEvaluateOnNewDocument", source=observer)
        run(True)
        run(False)
    except Exception:
        try:
            snapshot("last browser state")
        except Exception:
            pass
        raise
    finally:
        webdriver("DELETE", base)


def main(bundle, output):
    report = {"source": "ed99f55012eb7e2b8f4182158a19dbb91e661f09", "build_artifact": 17321159963,
              "physical_ime": "pending", "states": {}, "selections": {}}
    try:
        driver = shutil.which("chromedriver")
        if not driver and (driver_dir := os.environ.get("CHROMEWEBDRIVER")):
            driver = str(Path(driver_dir) / "chromedriver")
        if not driver:
            raise RuntimeError("The hosted runner has no ChromeDriver")
        with ThreadingHTTPServer(("127.0.0.1", 0), partial(LoopbackFiles, directory=bundle)) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            with tempfile.TemporaryFile() as driver_log:
                with subprocess.Popen([driver, "--port=9515", "--allowed-ips=127.0.0.1"],
                                      stdout=driver_log, stderr=subprocess.STDOUT) as process:
                    try:
                        wait_for(lambda: webdriver("GET", "/status").get("ready"), "ChromeDriver", 12)
                        controls(server.server_port, report)
                    finally:
                        process.terminate()
                        process.wait(timeout=8)
                        server.shutdown()
                        thread.join(timeout=2)
                        driver_log.seek(0)
                        report["driver_log"] = driver_log.read(3000).decode(errors="replace")
        report["status"] = "passed"
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = repr(exc)
        raise
    finally:
        output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
