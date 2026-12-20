"""Run the prepared UIA probe against two synthetic WPF windows, without GridCraft."""

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys


HERE = Path(__file__).resolve().parent
PROBE_DIGESTS = {
    "pane-uia.ps1": "eba00b41334f38942bb0522387414c3ababef3971fe1830bd66db457e65c77b4",
    "task-pane.py": "c1ab1ced839decb0fb95e48fb2aa0d4388e3ab366f50aba2ad6fc973a8e77d25",
}


def load_probe():
    spec = importlib.util.spec_from_file_location("task_pane", HERE / "task-pane.py")
    probe = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(probe)
    return probe


def rejects(operation, marker):
    try:
        operation()
    except RuntimeError as error:
        if marker in str(error):
            return True
        raise
    raise AssertionError(f"The probe accepted a rejected condition: {marker}")


def calibrate(out, report):
    report["probe_sha256"] = {
        name: hashlib.sha256((HERE / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        for name in PROBE_DIGESTS
    }
    assert report["probe_sha256"] == PROBE_DIGESTS, "A prepared probe file differs from its Git blob"
    probe = load_probe()
    report["desktop"] = probe.visible_desktop()
    assert report["desktop"]["visible"] and report["desktop"]["session"] != 0
    powershell = Path(shutil.which("powershell.exe")).resolve(strict=True)
    fixture_dir = out / "fixture"
    fixture_dir.mkdir()
    fixture = HERE / "uia-fixture.ps1"
    with (fixture_dir / "fixture.log").open("wb") as log:
        child = subprocess.Popen([powershell, "-NoLogo", "-NoProfile", "-NonInteractive", "-Sta", "-File", fixture,
                                  "-Directory", fixture_dir], stdout=log, stderr=subprocess.STDOUT)
        try:
            def read_file(name):
                if child.poll() is not None:
                    raise RuntimeError(f"The WPF fixture exited with code {child.returncode} before {name}")
                f = fixture_dir / name
                return json.loads(f.read_bytes()) if f.is_file() else None

            ready = probe.wait_for(lambda: read_file("ready.json"), "the two WPF HWNDs", 12)
            assert ready["process_id"] == child.pid and ready["watch"] != ready["selection"]
            report["fixture"] = ready

            def window(name, label, invoke=False):
                return probe.uia_readback(powershell, child.pid, ready[name], label, invoke)

            report["watch_before"] = window("watch", "Watch Window")
            report["selection_before"] = window("selection", "Selection")
            assert report["watch_before"]["visible_header_close_count"] == 1
            assert report["selection_before"]["visible_header_close_count"] == 1
            report["watch_invoke_rejected"] = rejects(
                lambda: window("watch", "Watch Window", True),
                "Refusing to invoke anything other than one enabled Close control in the Selection pane.",
            )
            report["selection_action"] = window("selection", "Selection", True)
            report["selection_event"] = probe.wait_for(lambda: read_file("selection-invoked.json"), "the synthetic Selection Close event", 12)
            assert report["selection_action"]["action"] == "Invoke"
            assert report["selection_event"] == {"selection_hidden": True, "watch_visible": True, "both_windows_visible": True}
            report["watch_after"] = window("watch", "Watch Window")
            report["selection_after"] = window("selection", "Selection")
            assert report["watch_after"]["visible_header_close_count"] == 1
            assert report["selection_after"]["visible_header_close_count"] == 0
            assert not (fixture_dir / "watch-invoked.json").exists()
            assert not (fixture_dir / "decoy.json").exists()
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=10)


if __name__ == "__main__":
    destination = Path(sys.argv[1]).resolve()
    destination.mkdir(parents=True)
    result = {"status": "failed", "scope": "Synthetic WPF UI Automation calibration on Windows."}
    try:
        calibrate(destination, result)
        result["status"] = "passed"
    except Exception as exc:
        result["error"] = repr(exc)
        log = destination / "fixture/fixture.log"
        if log.is_file():
            result["fixture_log_tail"] = log.read_bytes()[-2000:].decode("utf-8", "replace")
        raise
    finally:
        (destination / "windows-uia-calibration.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
