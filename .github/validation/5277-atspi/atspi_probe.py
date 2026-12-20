"""Exercise the AT-SPI bus and the task-pane Close action on an isolated X11 desktop."""

import json
import subprocess
import sys
import time
from pathlib import Path

import gi

gi.require_version("Atspi", "2.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Atspi, GLib, Gtk


def start_atspi():
    Atspi.init()
    Atspi.set_timeout(1600, 6000)


def children(node):
    for index in range(node.get_child_count()):
        child = node.get_child_at_index(index)
        if child is not None:
            yield child


def descendants(root):
    stack = [root]
    visited = 0
    while stack:
        node = stack.pop()
        visited += 1
        assert visited <= 3000, "Unexpectedly large AT-SPI subtree"
        yield node
        stack.extend(reversed(list(children(node))))


def application_windows(pid):
    for app in children(Atspi.get_desktop(0)):
        try:
            if app.get_process_id() == pid:
                yield from children(app)
        except GLib.Error:
            # An unrelated desktop application can exit during enumeration.
            continue


def poll(probe, description):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        result = probe()
        if result is not None:
            return result
        time.sleep(0.15)
    raise AssertionError(f"AT-SPI did not expose {description}")


def invoke(button):
    action = button.get_action_iface()
    assert action is not None, button.get_name()
    names = [action.get_action_name(index) for index in range(action.get_n_actions())]
    indices = [index for index, name in enumerate(names) if name.lower() in {"click", "activate", "press"}]
    assert len(indices) == 1, names
    assert action.do_action(indices[0]), names
    return names[indices[0]]


def calibration_window():
    window = Gtk.Window(title="AT-SPI GridCraft calibration")
    button = Gtk.Button(label="Activate calibration")
    button.connect("clicked", lambda widget: widget.set_label("Calibration invoked"))
    window.add(button)
    window.show_all()
    Gtk.main()


def calibrate(output):
    start_atspi()
    with subprocess.Popen([sys.executable, __file__, "--gtk-window"]) as process:
        try:
            def find_button(label):
                for window in application_windows(process.pid):
                    for node in descendants(window):
                        if node.get_role() == Atspi.Role.PUSH_BUTTON and node.get_name() == label:
                            return node
                return None

            button = poll(lambda: find_button("Activate calibration"), "the GTK calibration button")
            action = invoke(button)
            poll(lambda: find_button("Calibration invoked"), "the changed GTK label after AT-SPI invocation")
            output.write_text(json.dumps({"status": "passed", "action": action, "result": "Calibration invoked"}) + "\n")
        finally:
            process.terminate()


def extents(node):
    component = node.get_component_iface()
    if component is None:
        return None
    rect = component.get_extents(Atspi.CoordType.WINDOW)
    return (rect.x, rect.y, rect.width, rect.height) if rect.width > 0 and rect.height > 0 else None


def heading_name(node):
    if name := node.get_name():
        return name
    if text := node.get_text_iface():
        return text.get_text(0, -1)
    return ""


def inspect_panes(pid, first, second, control, probe, report, phase):
    start_atspi()
    observed = report["atspi"] = {"window_observations": []}
    initial_xid = report["initial_windows"][0]["xid"]
    x11 = {"watch": [w for w in report["two_windows"] if w["xid"] == initial_xid],
           "selection": [w for w in report["two_windows"] if w["xid"] != initial_xid]}
    assert all(len(windows) == 1 for windows in x11.values()), x11

    def inspect(window_id, pane_id, title):
        native = x11[pane_id][0]
        control("window.activate", {"window": window_id})
        subprocess.run(["xdotool", "windowactivate", "--sync", native["xid"]], check=True, timeout=8)
        probe(f"focus {title} before AT-SPI read", window_id, True)
        observation = {"control_window": window_id, "pane": pane_id, "native_window": native}
        observed["window_observations"].append(observation)

        def find_controls():
            frames = [window for window in application_windows(pid) if window.get_role() == Atspi.Role.FRAME]
            active = [frame for frame in frames if frame.get_state_set().contains(Atspi.StateType.ACTIVE)]
            x11_active = subprocess.check_output(["xdotool", "getactivewindow"], text=True, timeout=5).strip()
            observation.update({"x11_active": x11_active, "accessible_frames": len(frames),
                                "accessible_active_frames": len(active),
                                "accessible_window_names": [frame.get_name() for frame in frames]})
            if len(active) != 1 or x11_active != native["xid"]:
                return None
            nodes = list(descendants(active[0]))
            headings = [node for node in nodes
                        if node.get_role() == Atspi.Role.LABEL
                        and heading_name(node) == title and extents(node) is not None]
            if len(headings) != 1:
                observation["heading_matches"] = len(headings)
                return None
            heading = extents(headings[0])
            row = []
            for node in nodes:
                if node.get_role() != Atspi.Role.PUSH_BUTTON:
                    continue
                bounds = extents(node)
                if bounds and bounds[0] > heading[0] + heading[2] and abs(
                    (bounds[1] + bounds[3] / 2) - (heading[1] + heading[3] / 2)
                ) <= 12:
                    row.append((node, bounds))
            observation.update({"heading": title, "heading_bounds": heading,
                                "header_buttons": [{"name": n.get_name(), "bounds": b} for n, b in row]})
            return [node for node, _ in row if node.get_name() == "Close"]

        close = poll(find_controls, f"{title} in X11 window {native['title']}")
        assert len(close) == (1 if phase == "candidate" else 0), observation
        return close[0] if close else None

    inspect(first, "watch", "Watch Window")
    close = inspect(second, "selection", "Selection")
    if phase == "candidate":
        observed["second_pane_action"] = invoke(close)

        def closed():
            ui = control("ui.inspect")
            return ui if ui["activeWindow"] == second and ui["taskPane"] is None else None

        result = poll(closed, "the second pane closing without closing its window")
        observed["second_after_action"] = {"active": result["activeWindow"], "pane": result["taskPane"]}
        assert {window["window"] for window in control("window.list")} == {first, second}
        inspect(first, "watch", "Watch Window")
    observed["status"] = "passed"


if __name__ == "__main__":
    if sys.argv[1] == "--gtk-window":
        calibration_window()
    else:
        calibrate(Path(sys.argv[1]))
