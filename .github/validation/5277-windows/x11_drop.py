"""Provide a synthetic workbook through the X11 desktop drag-and-drop path."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time


def drop_workbook(cli, scratch, target_window):
    csv = scratch / "drop-specimen.csv"
    csv.write_text("Label,Count\nGridCraft drop specimen,27\n", encoding="utf-8")
    workbook = scratch / "drop-specimen.xlsx"
    subprocess.run([cli, "convert", csv, workbook], check=True, timeout=15)
    digest = hashlib.sha256(workbook.read_bytes()).hexdigest()
    source_log = scratch / "x11-drop-source.jsonl"

    def events():
        # An event may be in flight while the GTK child appends its record.
        return [json.loads(line) for line in source_log.read_text(encoding="utf-8").splitlines(keepends=True)
                if line.endswith("\n")]

    def mouse(*args):
        subprocess.run(["xdotool", *args], check=True, timeout=5)

    with source_log.open("wb") as log:
        source = subprocess.Popen(
            ["/usr/bin/python3", Path(__file__).resolve(), workbook],
            stdout=log, stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 10
            sender = None
            while time.monotonic() < deadline:
                ready = [e for e in events() if e["event"] == "ready"]
                if ready:
                    sender = str(ready[0]["xid"])
                    break
                if source.poll() is not None:
                    raise RuntimeError(source.stderr.read().decode("utf-8", "replace"))
                time.sleep(0.1)
            assert sender is not None, "The X11 drop source never mapped"
            # Begin inside the drag source, cross its drag threshold, then allow
            # XdndEnter and XdndPosition to be processed before releasing.
            mouse("mousemove", "--window", sender, "45", "35")
            mouse("mousedown", "1")
            try:
                mouse("mousemove", "--window", sender, "85", "42")
                time.sleep(0.25)
                mouse("mousemove", "--window", target_window, "330", "300")
                time.sleep(0.35)
                mouse("mousemove", "--window", target_window, "360", "320")
                time.sleep(0.35)
            finally:
                mouse("mouseup", "1")
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                observed = events()
                if any(e["event"] == "data_requested" for e in observed):
                    assert any(e["event"] == "drag_begin" for e in observed)
                    assert hashlib.sha256(workbook.read_bytes()).hexdigest() == digest
                    return workbook, {"fixture_sha256": digest, "target_xid": target_window,
                                      "source_events": observed}
                time.sleep(0.1)
            raise RuntimeError(f"The X11 target did not request the workbook URI: {events()}")
        finally:
            if source.poll() is None:
                source.terminate()
            source.communicate(timeout=5)


def run_source(workbook):
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkX11", "3.0")
    from gi.repository import Gdk, GdkX11, Gtk

    def event(name, **fields):
        print(json.dumps({"event": name, **fields}), flush=True)

    def offer(_widget, _context, selection, _info, _time):
        assert selection.set_uris([workbook.resolve().as_uri()])
        event("data_requested")

    window = Gtk.Window(title="GridCraft XLSX drop source")
    window.set_decorated(False)
    window.set_accept_focus(False)
    window.set_keep_above(True)
    window.set_default_size(200, 75)
    window.move(20, 45)
    source = Gtk.EventBox()
    source.add(Gtk.Label(label="Synthetic XLSX"))
    target = Gtk.TargetEntry.new("text/uri-list", 0, 1)
    source.drag_source_set(Gdk.ModifierType.BUTTON1_MASK, [target], Gdk.DragAction.COPY)
    source.connect("drag-begin", lambda *_: event("drag_begin"))
    source.connect("drag-data-get", offer)
    window.add(source)
    window.connect("destroy", Gtk.main_quit)
    window.connect("map-event", lambda *_: event("ready", xid=GdkX11.X11Window.get_xid(window.get_window())))
    window.show_all()
    Gtk.main()


if __name__ == "__main__":
    run_source(Path(sys.argv[1]))
