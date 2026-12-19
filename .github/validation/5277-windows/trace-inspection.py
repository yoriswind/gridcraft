"""Drive the desktop ribbon and read its trace counts through the standalone CLI."""
import csv
from datetime import UTC, datetime
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import time


# Reuse the X11 window and command probes from the existing desktop smoke.
import runpy

smoke = runpy.run_path(str(Path(__file__).with_name("task-pane.py")))
app_windows, command, wait_for = (smoke[name] for name in ("app_windows", "command", "wait_for"))
HEAD = "db97ddba337ce355c1bd6cc4a12f589f044ec339"
FONTS = "37827adc41fd165f9a9234ac40f94dbad353aa69"
ZERO = {"activeSheetEligibleArrowCount": 0, "activeSheetErrorArrowCount": 0}
ONE = {"activeSheetEligibleArrowCount": 1, "activeSheetErrorArrowCount": 0}


def find_precedents_button(xid, picture):
    command("import", "-window", xid, picture)
    ocr_input = picture.with_name("ribbon-ocr.png")
    command("convert", picture, "-crop", "1600x235+0+0", "+repage", "-resize", "200%", ocr_input)
    tsv = command("tesseract", ocr_input, "stdout", "--psm", "11", "tsv")
    words = []
    for row in csv.DictReader(tsv.splitlines(), delimiter="\t"):
        if row["level"] == "5" and row["text"]:
            words.append((row["text"].casefold(), *(int(row[k]) for k in ("left", "top", "width", "height"))))
    hits = []
    for name, lx, ly, lw, lh in words:
        if name != "trace":
            continue
        for other, rx, ry, rw, rh in words:
            if other == "precedents" and abs(ly - ry) <= 8 and 0 <= rx - (lx + lw) <= 45:
                hits.append(((lx + rx + rw) // 4, (min(ly, ry) + max(ly + lh, ry + rh)) // 4))
    if len(hits) == 1:
        return hits[0]
    return None


def exercise(process, cli, port, env, out, report):
    def control(method, params=None, waiting=False):
        if process.poll() is not None:
            raise RuntimeError(f"GridCraft exited before {method} with code {process.returncode}")
        result = subprocess.run(
            [cli, "send", str(port), method, json.dumps(params or {}, separators=(",", ":"))],
            env=env, capture_output=True, encoding="utf-8", timeout=8,
        )
        if result.returncode:
            if waiting:
                return None
            error = result.stderr.replace(env["GRIDCRAFT_CONTROL_TOKEN"], "[isolated test token]").strip()
            raise RuntimeError(f"{method}: {error}")
        return json.loads(result.stdout)

    def counts():
        return control("ui.inspect")["trace"]

    def one_arrow():
        observed = counts()
        return observed if observed == ONE else None

    def selected(cell):
        control("selection.set", {"cell": cell})

    def put(cell, expression):
        control("cell.set", {"cell": cell, "input": expression})

    before = wait_for(lambda: control("ui.inspect", waiting=True), "standalone Control startup", 50)
    assert before["trace"] == ZERO
    report["startup"] = before["trace"]
    windows = wait_for(lambda: app_windows(process.pid), "mapped GridCraft X11 window", 20)
    assert len(windows) == 1
    xid = windows[0]["xid"]
    report["window"] = windows[0]
    command("xdotool", "windowactivate", "--sync", xid)

    put("A40", "7")
    put("B40", "=A40")
    put("D40", "=D40")
    selected("B40")
    control("ui.ribbonTab", {"tab": "Formulas"})
    assert len(control("formulas.tracePrecedents")) == 1
    assert counts() == ZERO, "The engine-only query must leave the overlay empty"
    workbook = control("document.inspect")
    button = wait_for(
        lambda: find_precedents_button(xid, out / "ribbon-before.png"),
        "one visible Trace Precedents button to click", 15,
    )
    report["button"] = {"label": "Trace Precedents", "position": button}

    def click_trace():
        command("xdotool", "mousemove", "--window", xid, str(button[0]), str(button[1]), "click", "1")

    click_trace()
    report["positive"] = wait_for(one_arrow, "one distinct trace arrow", 10)
    after = control("document.inspect")
    for key in ("activeCell", "selection", "dirty", "undo", "redo"):
        assert after[key] == workbook[key], key
    report["unchanged_fields"] = ["activeCell", "selection", "dirty", "undo", "redo"]
    command("import", "-window", xid, out / "positive.png")

    put("A40", "8")
    report["after_edit"] = counts()
    assert report["after_edit"] == ZERO
    selected("D40")
    self_trace = control("formulas.tracePrecedents")
    assert isinstance(self_trace, list) and self_trace
    report["self_precedent_raw_arrow_count"] = len(self_trace)
    click_trace()
    report["self_precedent"] = []
    for _ in range(5):
        time.sleep(0.1)
        observed = counts()
        assert observed == ZERO, observed
        report["self_precedent"].append(observed)
    command("import", "-window", xid, out / "self-precedent.png")

    selected("B40")
    click_trace()
    report["positive_control_repeat"] = wait_for(one_arrow, "one distinct arrow after the negative control", 10)
    control("app.quit")


def run(source, out):
    out.mkdir(parents=True, exist_ok=True)
    report = {"source": HEAD, "fonts": FONTS, "observed_at": datetime.now(UTC).isoformat()}
    log_path = None
    token = secrets.token_hex(32)
    try:
        assert command("git", "rev-parse", "HEAD", cwd=source) == HEAD
        assert command("git", "rev-parse", "HEAD", cwd=Path(os.environ["CRAFT_FONTS_DIR"])) == FONTS
        command("git", "diff", "--exit-code", cwd=source)
        report["tree"] = command("git", "rev-parse", "HEAD^{tree}", cwd=source)
        report["compiler"] = command("rustc", "--version")
        subprocess.run(["cargo", "build", "--locked", "-p", "gridcraft", "-p", "gridcraft-cli"],
                       cwd=source, check=True)
        target = Path(os.environ["CARGO_TARGET_DIR"]) / "debug"
        app, cli = target / "gridcraft", target / "gridcraft-cli"
        report["application_sha256"] = hashlib.sha256(app.read_bytes()).hexdigest()
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        scratch = out.parent / "gridcraft-5616-session"
        scratch.mkdir()
        runtime = scratch / "runtime"
        runtime.mkdir(mode=0o700)
        env = os.environ.copy()
        env.update(XDG_CONFIG_HOME=str(scratch), XDG_DATA_HOME=str(scratch),
                   XDG_RUNTIME_DIR=str(runtime), GRIDCRAFT_CONTROL_TOKEN=token)
        log_path = scratch / "app-stderr.log"
        with log_path.open("wb") as log:
            process = subprocess.Popen([app, "--sample", "sales", "--control", str(port),
                                        "--automation-read-root", scratch, "--automation-write-root", scratch],
                                       cwd=scratch, env=env, stdout=log, stderr=subprocess.STDOUT)
            try:
                exercise(process, cli, port, env, out, report)
                report["quit_exit"] = process.wait(timeout=12)
                assert report["quit_exit"] == 0
                report["status"] = "passed"
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=10)
        report["scope"] = "A hosted Linux X11 desktop and the standalone authenticated GridCraft CLI."
    except Exception as exc:
        report.update(status="failed", error=repr(exc))
        if log_path is not None and log_path.exists():
            with log_path.open("rb") as log:
                log.seek(max(0, log_path.stat().st_size - 12_000))
                report["app_error_tail"] = log.read().decode("utf-8", "replace").replace(token, "[isolated test token]")
        raise
    finally:
        (out / "trace-inspection.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run(Path(sys.argv[1]), Path(sys.argv[2]))
