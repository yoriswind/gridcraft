"""Export the two synthetic #5381 workbooks and exercise the old PDF text path."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from zipfile import ZipFile


SOURCE = os.environ["GITHUB_SHA"]
FONT = "37827adc41fd165f9a9234ac40f94dbad353aa69"
FIXTURES = {
    "metadata-only": "8ed8c5187846c889563c02d6ea55165757ca28541a9f3f978454c63b75b0739d",
    "stored-prefix": "906ed96c6cb08b53a38468b13373269588c429d4918d82a75fba44ad7b892bdb",
}
VISIBLE = "Visible note 402"
HIDDEN = "Hidden note 907"
PREFIX = "Fixture:"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def command(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, encoding="utf-8", capture_output=True).stdout.strip()


def workbook_parts(path, expected_sha, expected_text):
    assert sha(path.read_bytes()) == expected_sha, path.name
    with ZipFile(path) as z:
        entries = {name: sha(z.read(name)) for name in z.namelist()}
        comments = ET.fromstring(z.read("xl/comments1.xml"))
        notes = {
            note.attrib["ref"]: "".join(t.text or "" for t in note.findall(".//{*}t"))
            for note in comments.findall(".//{*}comment")
        }
        assert notes == {"A1": expected_text, "A2": HIDDEN}, notes
        setup = ET.fromstring(z.read("xl/worksheets/sheet1.xml")).find(".//{*}pageSetup")
        assert setup.attrib["cellComments"] == "asDisplayed"
    return entries


def export(binary, fixture, output, name):
    pdf = output / (name + ".pdf")
    text = output / (name + ".txt")
    subprocess.run([binary, "convert", fixture, pdf], check=True)
    subprocess.run(["pdftotext", "-layout", pdf, text], check=True)
    page_count = re.search(r"^Pages:\s+(\d+)$", command("pdfinfo", pdf), re.MULTILINE)
    assert page_count, name
    contents = " ".join(text.read_text(encoding="utf-8").split())
    return {
        "pages": int(page_count[1]),
        "visible_note_count": contents.count(VISIBLE),
        "hidden_note_count": contents.count(HIDDEN),
        "author_prefix_count": contents.count(PREFIX),
        "body_one_count": contents.count("Body one"),
        "body_two_count": contents.count("Body two"),
        "pdf_sha256": sha(pdf.read_bytes()),
        "text_sha256": sha(text.read_bytes()),
    }


def main(source, fixtures, output):
    output.mkdir()
    report = {"source": SOURCE, "fonts": FONT, "input_sha256": FIXTURES, "exports": {}}
    try:
        assert command("git", "rev-parse", "HEAD", cwd=source) == SOURCE
        assert command("git", "rev-parse", "HEAD", cwd=os.environ["CRAFT_FONTS_DIR"]) == FONT
        command("git", "diff", "--exit-code", cwd=source)
        report["source_tree"] = command("git", "rev-parse", "HEAD^{tree}", cwd=source)
        report["cargo_lock_sha256"] = sha((source / "Cargo.lock").read_bytes())
        report["rustc"] = command("rustc", "--version")
        plain = workbook_parts(fixtures / "metadata-only.xlsx", FIXTURES["metadata-only"], VISIBLE)
        prefix = workbook_parts(fixtures / "stored-prefix.xlsx", FIXTURES["stored-prefix"], PREFIX + "\n" + VISIBLE)
        assert plain.keys() == prefix.keys()
        assert [name for name in plain if plain[name] != prefix[name]] == ["xl/comments1.xml"]

        binary = Path(os.environ["CARGO_TARGET_DIR"]) / "debug" / "gridcraft-cli"
        subprocess.run(["cargo", "build", "--locked", "-p", "gridcraft-cli"], cwd=source, check=True)
        report["exact_binary_sha256"] = sha(binary.read_bytes())
        for name in FIXTURES:
            report["exports"][name] = export(binary, fixtures / (name + ".xlsx"), output, name)
        for observed in report["exports"].values():
            assert observed["pages"] == 1 and observed["visible_note_count"] == 1
            assert observed["hidden_note_count"] == 0
            assert observed["body_one_count"] == observed["body_two_count"] == 1
        assert report["exports"]["metadata-only"]["author_prefix_count"] == 0
        assert report["exports"]["stored-prefix"]["author_prefix_count"] == 1

        file = source / "crates/engine/src/cmd/print/notes.rs"
        original = file.read_bytes()
        predicate = b"text: note.unchanged_legacy_note_text().and_then(|original| original.stored_text.as_deref()).unwrap_or(&note.text),"
        assert original.count(predicate) == 1
        try:
            file.write_bytes(original.replace(predicate, b"text: &note.text,", 1))
            diff = command("git", "diff", "--", "crates/engine/src/cmd/print/notes.rs", cwd=source)
            report["negative_control_diff"] = diff
            subprocess.run(["cargo", "build", "--locked", "-p", "gridcraft-cli"], cwd=source, check=True)
            report["negative_binary_sha256"] = sha(binary.read_bytes())
            assert report["negative_binary_sha256"] != report["exact_binary_sha256"]
            negative = export(binary, fixtures / "stored-prefix.xlsx", output, "reverted-note-text")
            report["exports"]["reverted-note-text"] = negative
            assert negative["pages"] == 1 and negative["body_one_count"] == negative["body_two_count"] == 1
            assert negative["visible_note_count"] == 1
            assert negative["hidden_note_count"] == negative["author_prefix_count"] == 0
        finally:
            file.write_bytes(original)
            command("git", "diff", "--exit-code", cwd=source)
        report["status"] = "passed"
    except Exception as exc:
        report["status"] = "failed"
        report["error"] = repr(exc)
        raise
    finally:
        (output / "readback.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(report))


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
