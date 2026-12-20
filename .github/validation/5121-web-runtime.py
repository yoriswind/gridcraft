"""Exercise the published artifact in Chromium without claiming a physical IME trial."""
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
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
    def __init__(self, *args, canvas_focused, **kwargs):
        self.canvas_focused = canvas_focused
        super().__init__(*args, **kwargs)

    def log_message(self, *_):
        pass

    def do_POST(self):
        if self.path != "/_gridcraft_ime_canvas_focused":
            self.send_error(404)
            return
        self.canvas_focused.set()
        self.send_response(204)
        self.end_headers()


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


def hangul_witness(events):
    return {
        "trusted_preedit": [event.get("data") for event in events
                            if event.get("trusted") and event.get("type") == "compositionupdate"],
        "trusted_insert_text": [event.get("data") for event in events
                                if event.get("trusted") and event.get("type") == "input"
                                and event.get("inputType") == "insertText"
                                and event.get("composing") is False],
    }


def witnessed_first_syllable(witness):
    return "\ud55c" in witness["trusted_preedit"] and witness["trusted_insert_text"] == ["\ud55c"]


def controls(server_port, report, canvas_focused):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        raise RuntimeError("The hosted runner has no supported Chromium binary")
    os_ime = os.environ.get("GRIDCRAFT_IBUS_DIAGNOSTIC") == "1"
    chrome_args = [
        "--ozone-platform=x11", "--window-size=1120,980", "--enable-unsafe-swiftshader",
        "--disable-background-networking", "--disable-sync", "--no-first-run",
    ]
    if os_ime:
        chrome_args.append("--gtk-version=3")
    session = webdriver("POST", "/session", {"capabilities": {"alwaysMatch": {
        "browserName": "chrome",
        "goog:chromeOptions": {"binary": chrome, "args": chrome_args},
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

    def native(*keys, delay_ms=170):
        active = subprocess.check_output(["xdotool", "getactivewindow"], text=True, timeout=5).strip()
        assert active == report["ime_chrome_window"], "The calibrated Chromium window lost X11 focus"
        subprocess.run(["xdotool", "key", "--clearmodifiers", "--delay", str(delay_ms), *keys], check=True, timeout=8)

    def calibrate():
        cdp("Page.navigate", url=f"http://127.0.0.1:{server_port}/ime-control.html")
        wait_for(lambda: evaluate("Boolean(document.getElementById('probe') && window.gridcraftImeEvidence)"),
                 "plain Chromium input")
        matches = subprocess.check_output(
            ["xdotool", "search", "--onlyvisible", "--name", "GridCraft OS IME Probe"],
            text=True, timeout=5,
        ).split()
        assert len(matches) == 1, matches
        report["ime_chrome_window"] = matches[0]
        subprocess.run(["xdotool", "windowactivate", "--sync", matches[0]], check=True, timeout=8)
        evaluate("document.getElementById('probe').focus()")
        # Set the engine after Chromium owns the input context. A selection
        # made while setting up the runner is insufficient evidence for it.
        subprocess.run(["ibus", "engine", "hangul"], check=True, timeout=5)
        report["engine_after_browser_focus"] = subprocess.check_output(
            ["ibus", "engine"], text=True, timeout=5,
        ).strip()
        assert report["engine_after_browser_focus"] == "hangul"
        native("g", "k", "s", "Return")
        time.sleep(0.4)
        result = snapshot("IBus calibration in plain HTML input")
        text = evaluate("document.getElementById('probe').value")
        report["plain_input"] = text
        report["calibration_witness"] = hangul_witness(result["events"])
        assert text == "\ud55c", f"The Chromium/IBus calibration produced {text!r}"
        # Chromium can clear preedit before delivering the trusted text commit.
        assert witnessed_first_syllable(report["calibration_witness"]), "The calibration lacked trusted Hangul preedit and committed text"

    def emulate(coarse):
        cdp("Emulation.setDeviceMetricsOverride", width=1024, height=768, deviceScaleFactor=1, mobile=coarse)
        cdp("Emulation.setTouchEmulationEnabled", enabled=coarse, maxTouchPoints=1)

    def run(coarse, explicit=False, keep_passive_input=False, input_hint=None, key_at_canvas_focus=False):
        mode = ("coarse explicit" if explicit else "coarse") if coarse else "fine"
        if keep_passive_input:
            mode = "coarse kept input" if input_hint is None else "coarse kept input with hint"
        settled_mode = mode
        if key_at_canvas_focus:
            mode = f"{mode} key at canvas focus"
        startup_coarse = coarse and not keep_passive_input
        emulate(startup_coarse)
        cdp("Page.navigate", url=f"http://127.0.0.1:{server_port}/index.html?webgl&profile={mode.replace(' ', '-')}")
        wait_for(
            lambda: evaluate("Boolean(window.gridcraftImeEvidence && typeof window.gridcraft?.execute === 'function' && !document.getElementById('gridcraft_loading'))"),
            f"{mode} startup", 50,
        )
        start = snapshot(f"{mode} startup")
        assert (start["coarse"], start["noHover"], start["fine"], start["hover"]) == (
            startup_coarse, startup_coarse, not startup_coarse, not startup_coarse
        ), start
        assert start["events"][0]["label"] == "before app startup", start
        agent = '''document.querySelector('#gridcraft_canvas + input[type="text"][autocapitalize="off"]')'''
        if keep_passive_input:
            # The app chooses its passive IME policy at startup. Keep the ordinary
            # request, then switch the browser to coarse media without reloading.
            wait_for(lambda: evaluate(f"document.activeElement === {agent}"), f"{mode} initial text agent")
            if input_hint is not None:
                evaluate(f"{agent}.setAttribute('inputmode', {json.dumps(input_hint)})")
            emulate(coarse)
            switched = snapshot(f"{mode} after switching to coarse media")
            assert switched["coarse"] and switched["noHover"] and not switched["fine"] and not switched["hover"]
        elif coarse:
            wait_element("CANVAS", f"{mode} startup settled")
        x, y, _, _ = wait_for(lambda: evaluate("window.gridcraft.uiInspect().then(v => v.grid)"), f"{mode} grid bounds")
        previous = cell()
        x, y = x + 93, y + 32
        if not key_at_canvas_focus:
            send_pointer(x, y, coarse)
            selected = wait_for(lambda: (now if (now := cell()) != previous else None), f"{mode} passive selection")
            expected_surface = "CANVAS" if startup_coarse else "INPUT"
            wait_element(expected_surface, f"{mode} selected cell focus")
            assert evaluate("window.gridcraft.uiInspect().then(v => v.editor === null)"), "Passive selection opened the cell editor"
        else:
            selected = report["selections"][settled_mode]
            assert selected != previous, "The tap must target a different cell from startup"
        report["selections"][mode] = selected
        if os_ime:
            if explicit:
                native("F2")
                wait_element("INPUT", "coarse deliberate editor focus")
            cell_value = "window.gridcraft.execute('cell.get', {cell: " + json.dumps(selected) + "}).then(v => v.input)"
            assert evaluate(cell_value) in ("", None), "The IME test cell must start blank"
            start = snapshot(f"{mode} before native keys")
            if keep_passive_input:
                assert evaluate(f"document.activeElement === {agent}"), "Passive selection lost its text agent"
                assert start["active"]["inputMode"] == input_hint, start["active"]
            if key_at_canvas_focus:
                canvas_focused.clear()
                evaluate("""document.addEventListener("focusin", function observedCanvas(event) {
                    if (event.target.id !== "gridcraft_canvas") return;
                    document.removeEventListener("focusin", observedCanvas, true);
                    void fetch("/_gridcraft_ime_canvas_focused", {method: "POST"});
                }, true)""")

                def type_at_focus():
                    if not canvas_focused.wait(5):
                        raise RuntimeError("The tap did not transfer focus to the canvas")
                    native("g", delay_ms=0)
                    time.sleep(0.17)
                    native("k", "s", "Return")

                with ThreadPoolExecutor(max_workers=1) as keyboard:
                    typed = keyboard.submit(type_at_focus)
                    send_pointer(x, y, coarse)
                    typed.result(timeout=15)
            else:
                native("g", "k", "s", "Return")
            time.sleep(0.5)
            draft = evaluate("window.gridcraft.uiInspect().then(v => v.editor?.text ?? null)")
            if draft is not None:
                native("Return")
                wait_for(lambda: evaluate("window.gridcraft.uiInspect().then(v => v.editor === null)"), "commit editor")
            end = snapshot(f"{mode} after native keys")
            events = end["events"][len(start["events"]):]
            first_press = next(event for event in events if event.get("type") == "keydown" and event.get("trusted"))
            result = {"cell": selected, "draft": draft, "committed": evaluate(cell_value),
                      "first_key_target": first_press["target"],
                      "witness": hangul_witness(events)}
            if key_at_canvas_focus:
                prior_value = "window.gridcraft.execute('cell.get', {cell: " + json.dumps(previous) + "}).then(v => v.input)"
                result["previous_cell"] = previous
                result["previous_cell_value"] = evaluate(prior_value)
            report["ime"][mode] = result
            return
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
        if os_ime:
            report["ime"] = {}
            calibrate()
            run(False)
            run(True)
            run(True, explicit=True)
            report["ime_controls_exact"] = all(
                report["ime"][mode]["committed"] == "\ud55c"
                and witnessed_first_syllable(report["ime"][mode]["witness"])
                for mode in ("fine", "coarse explicit")
            )
            assert report["ime_controls_exact"], "Trusted fine-pointer and deliberate-editor controls must pass"
            run(True, keep_passive_input=True)
            run(True, keep_passive_input=True, input_hint="none")
            run(True, keep_passive_input=True, input_hint="none", key_at_canvas_focus=True)
            settled = report["ime"]["coarse kept input with hint"]
            assert settled["committed"] == "\ud55c" and witnessed_first_syllable(settled["witness"]), "The settled hint control must pass"
            return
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
        if os.environ.get("GRIDCRAFT_IBUS_DIAGNOSTIC") == "1":
            report["ime_scope"] = "Linux X11 keyboard events, IBus Hangul, and Chromium. Coarse pointer is emulated."
            (bundle / "ime-control.html").write_text(
                "<!doctype html><meta charset=utf-8><title>GridCraft OS IME Probe</title>"
                "<label>Hangul calibration <input id=probe></label>", encoding="utf-8",
            )
        driver = shutil.which("chromedriver")
        if not driver and (driver_dir := os.environ.get("CHROMEWEBDRIVER")):
            driver = str(Path(driver_dir) / "chromedriver")
        if not driver:
            raise RuntimeError("The hosted runner has no ChromeDriver")
        canvas_focused = Event()
        handler = partial(LoopbackFiles, directory=bundle, canvas_focused=canvas_focused)
        with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            with tempfile.TemporaryFile() as driver_log:
                with subprocess.Popen([driver, "--port=9515", "--allowed-ips=127.0.0.1"],
                                      stdout=driver_log, stderr=subprocess.STDOUT) as process:
                    try:
                        wait_for(lambda: webdriver("GET", "/status").get("ready"), "ChromeDriver", 12)
                        controls(server.server_port, report, canvas_focused)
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
