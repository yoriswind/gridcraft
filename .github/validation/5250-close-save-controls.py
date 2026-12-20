"""Exercise the shipped close-save tests and two independent source controls."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

SOURCE = "57a8ed9302a864255f2528460981bcae39b51541"
TREE = "71f407abe362cc1e2e832a91b880cb79d133a175"
BASE = "9bdd8e9f47f5de22da6d41a4e7849948c3914a68"
FONTS = "37827adc41fd165f9a9234ac40f94dbad353aa69"
DISK = "closing_an_edited_csv_saves_a_workbook_and_leaves_the_csv_unchanged"
BYTES = "closing_an_edited_csv_opened_from_bytes_saves_a_workbook"
ZOOM = "default_zoom_from_command_search_opens_the_options_page_and_a_percent_sets_it"
SECOND_WARNING = "closing_goes_on_after_a_second_save_loss_question"
QUIT = "crates/ui-egui/src/app/quit.rs"
COMMANDS = "crates/ui-egui/src/app/commands.rs"
FALLBACK = b".or(doc.wb.source_path.as_deref())"
GUARD_START = b'        if id == "file.save"\n            && self.after_save.is_some_and(|after| after.close)\n'
GUARD_END = b"        // A menu-style save that would lose something"


def git(root, *args, data=None, env=None):
    return subprocess.run(
        ["git", *args], cwd=root, input=data, env=env, check=True, capture_output=True, timeout=30
    ).stdout


def assert_clean_source(root):
    assert git(root, "rev-parse", "HEAD").decode().strip() == SOURCE
    assert git(root, "rev-parse", "HEAD^{tree}").decode().strip() == TREE
    assert not git(root, "status", "--porcelain", "--untracked-files=no"), "Tracked files differ from Ready"


def check_control(root, index, path, bits, expected_blob, expected_tree):
    blob = git(root, "hash-object", "-w", "--stdin", data=bits).decode().strip()
    assert blob == expected_blob, f"Control blob drift at {path}: {blob}"
    env = {**os.environ, "GIT_INDEX_FILE": str(index)}
    git(root, "read-tree", SOURCE, env=env)
    git(root, "update-index", "--cacheinfo", f"100644,{blob},{path}", env=env)
    tree = git(root, "write-tree", env=env).decode().strip()
    assert tree == expected_tree, f"Control tree drift at {path}: {tree}"
    return {"path": path, "blob": blob, "tree": tree}


def build_test_executable(root, out, label):
    stdout = out / (label + "-cargo.jsonl")
    stderr = out / (label + "-cargo.stderr")
    with stdout.open("wb") as events, stderr.open("wb") as log:
        result = subprocess.run(
            ["cargo", "test", "--locked", "-p", "gridcraft-ui-egui", "--test", "it", "--no-run",
             "--message-format=json"],
            cwd=root, stdout=events, stderr=log, timeout=1800,
        )
    if result.returncode:
        print(stderr.read_text(errors="replace")[-5500:])
        raise RuntimeError(f"{label} test compilation exited {result.returncode}")
    binaries = []
    for line in stdout.read_text(encoding="utf-8").splitlines():
        event = json.loads(line)
        if event.get("reason") == "compiler-artifact" and event["target"]["name"] == "it" and event.get("executable"):
            binaries.append(Path(event["executable"]))
    executable, = binaries
    return executable


def run_cases(root, out, label, executable, checks):
    outcomes = []
    with tempfile.TemporaryDirectory(dir=out, prefix=label + "-") as scratch:
        env = {**os.environ, "TMPDIR": scratch}
        for name, expected_panics in checks:
            case = "file_menu::" + name
            proc = subprocess.run(
                [str(executable), "--exact", case, "--nocapture"], cwd=root / "crates/ui-egui", env=env,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120, encoding="utf-8", errors="replace",
            )
            log = out / f"{label}-{name}.log"
            log.write_text(proc.stdout, encoding="utf-8")
            print(label, case, "exit", proc.returncode, flush=True)
            assert "running 1 test" in proc.stdout, f"Test filter did not execute one case: {log.name}"
            if expected_panics:
                assert proc.returncode != 0 and f"test {case} ... FAILED" in proc.stdout, log.name
                assert re.search(expected_panics, proc.stdout), f"Unexpected failure boundary: {log.name}"
            else:
                assert proc.returncode == 0 and f"test {case} ... ok" in proc.stdout, log.name
            outcomes.append({"test": case, "exit": proc.returncode, "log": log.name,
                             "result": "expected_assertion_failure" if expected_panics else "passed"})
    return outcomes


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("source", type=Path)
    args.add_argument("output", type=Path)
    args.add_argument("--verify-only", action="store_true")
    args = args.parse_args()
    root = args.source.resolve()
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=True)
    report = {"source": SOURCE, "source_tree": TREE, "source_base": BASE, "fonts": FONTS, "phases": {}}
    try:
        assert_clean_source(root)
        assert git(root, "rev-parse", "HEAD^2").decode().strip() == BASE
        quit_source = git(root, "show", f"{SOURCE}:{QUIT}")
        command_source = git(root, "show", f"{SOURCE}:{COMMANDS}")
        assert quit_source.count(FALLBACK) == command_source.count(GUARD_START) == 1
        lo = command_source.index(GUARD_START)
        hi = command_source.index(GUARD_END, lo)
        assert b"Choose a workbook format (.xlsx or .json)" in command_source[lo:hi]
        controls = (
            ("no-import-filename", QUIT, quit_source.replace(FALLBACK, b"", 1),
             "76b7c8d92fb6dacbe59aa15b8f39b24708916ef2", "bfcb2f399c3b58c48b7a2a99198b4527422a15d9",
             ((BYTES, r"tests/it/file_menu\.rs:(798|816|818|819|824|826|830):"), (DISK, None))),
            ("no-copy-destination-guard", COMMANDS, command_source[:lo] + command_source[hi:],
             "c68b89b0eb38966cebd0a0c32a84644a79ae12ca", "47343e27eb98fca013ca9584dc94c7b52cf21efe",
             ((DISK, r"tests/it/file_menu\.rs:(765|767|768|770|773):"), (ZOOM, None))),
        )
        index = out / ".control-index"
        assert not index.exists(), "The proof directory contains a previous control index"
        try:
            for label, path, bits, blob, tree, _ in controls:
                report["phases"][label] = check_control(root, index, path, bits, blob, tree)
        finally:
            index.unlink(missing_ok=True)
        if args.verify_only:
            report["status"] = "verified_source_seals"
            return
        assert git(Path(os.environ["CRAFT_FONTS_DIR"]), "rev-parse", "HEAD").decode().strip() == FONTS
        report["rustc"] = subprocess.check_output(["rustc", "--version"], text=True).strip()
        baseline = build_test_executable(root, out, "ready")
        report["phases"]["ready"] = run_cases(root, out, "ready", baseline, tuple(
            (name, None) for name in (DISK, BYTES, ZOOM, SECOND_WARNING)
        ))
        for label, path, bits, _, _, cases in controls:
            file = root / path
            original = file.read_bytes()
            try:
                file.write_bytes(bits)
                executable = build_test_executable(root, out, label)
                report["phases"][label]["tests"] = run_cases(root, out, label, executable, cases)
            finally:
                file.write_bytes(original)
            assert_clean_source(root)
        report["status"] = "passed"
    except Exception as error:
        report.update(status="failed", error=repr(error))
        raise
    finally:
        (out / "summary.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
