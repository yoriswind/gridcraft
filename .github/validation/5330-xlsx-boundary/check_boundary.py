"""Verify the XLSX fidelity check with complete and bounded workbook reads."""

from io import BytesIO
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import fixtures


SOURCE = "b94532b2383f18c6c4d85bf6a322e696b895ebe4"
TREE = "0813bcd7a23b078467634cfff63f24316a03f89b"
INCOMPLETE = "could not check hidden form-control drawings"
LOST = "lost hidden DrawingML link"
PROPERTIES = "xl/ctrlProps/control.xml"


def package_with_extension(linked):
    parts = original_package_parts(linked)
    properties = parts[PROPERTIES]
    assert properties.endswith("/>")
    parts[PROPERTIES] = properties[:-2] + "><extLst/></formControlPr>"
    return parts


original_package_parts = fixtures.package_parts
original_write_sheet = fixtures.write_sheet


def write_sheet_with_wrapped_references(out, encoding, complete):
    sheet = BytesIO()
    rows = original_write_sheet(sheet, encoding, complete)
    direct = '<drawing r:id="rDrawing"/><legacyDrawing r:id="rVml"/>'
    wrapped = (
        f'<mc:AlternateContent><mc:Choice xmlns:probe="{fixtures.X14}" Requires="probe">'
        f'{direct}</mc:Choice></mc:AlternateContent>'
    )
    before, after = direct.encode(encoding), wrapped.encode(encoding)
    body = sheet.getvalue()
    assert body.count(before) == 1
    out.write(body.replace(before, after))
    return rows


def observe(binary, directory, name, target_bytes, properties_parts, writer=original_write_sheet):
    path = directory / f"{name}.xlsx"
    with (
        patch.object(fixtures, "CAP", target_bytes),
        patch.object(fixtures, "package_parts", properties_parts),
        patch.object(fixtures, "write_sheet", writer),
    ):
        rows = fixtures.generate(path, "retained-utf8")
        fixture = fixtures.inspect(path, "retained-utf8", rows)
    result = subprocess.run(
        [binary, "check", "--json", "--max-report", "32", str(path)],
        capture_output=True, encoding="utf-8", timeout=120,
    )
    files = json.loads(result.stdout)["files"]
    assert len(files) == 1
    checked = files[0]
    round_trip = checked["roundTrip"]
    diagnostics = [
        example
        for category in round_trip["categories"].values()
        for example in category["examples"]
        if INCOMPLETE in example or LOST in example
    ]
    return {
        "fixture": fixture,
        "exit": result.returncode,
        "opened": checked["opened"],
        "open_error": checked["error"],
        "round_trip_error": round_trip["error"],
        "differing_categories": round_trip["differing"],
        "control_link_diagnostics": diagnostics,
    }


def main():
    binary, destination = (Path(value).resolve() for value in sys.argv[1:])
    destination.mkdir(parents=True, exist_ok=True)
    report = {"status": "failed", "source": SOURCE, "tree": TREE, "limit_bytes": fixtures.CAP}
    try:
        small = report["below_limit"] = observe(binary, destination, "below-limit", 1024 * 1024, package_with_extension)
        large = report["above_limit"] = observe(binary, destination, "above-limit", fixtures.CAP, package_with_extension)
        attributes_only = report["above_limit_attributes_only"] = observe(
            binary, destination, "above-limit-attributes-only", fixtures.CAP, original_package_parts,
        )
        small_attributes_only = report["below_limit_attributes_only"] = observe(
            binary, destination, "below-limit-attributes-only", 1024 * 1024, original_package_parts,
        )
        wrapped = report["wrapped_references"] = observe(
            binary, destination, "wrapped-references", 1024 * 1024,
            original_package_parts, write_sheet_with_wrapped_references,
        )
        for observed in (small, large, attributes_only, small_attributes_only, wrapped):
            assert observed["opened"] and observed["round_trip_error"] is None
            assert observed["fixture"]["drawing_control_link"] == fixtures.CONTROL_ID
            assert observed["exit"] == 1
        assert small["fixture"]["worksheet_bytes"] < fixtures.CAP < large["fixture"]["worksheet_bytes"]
        assert small_attributes_only["fixture"]["worksheet_bytes"] == small["fixture"]["worksheet_bytes"]
        assert attributes_only["fixture"]["worksheet_bytes"] == large["fixture"]["worksheet_bytes"]
        assert wrapped["fixture"]["worksheet_bytes"] < fixtures.CAP
        for below in (small, small_attributes_only, wrapped):
            assert any(f"{LOST} for form control 1025" in line for line in below["control_link_diagnostics"])
            assert not any(INCOMPLETE in line for line in below["control_link_diagnostics"])
        for above in (large, attributes_only):
            assert any(INCOMPLETE in line for line in above["control_link_diagnostics"])
            assert not any(LOST in line for line in above["control_link_diagnostics"])
        report["status"] = "verified_complete_and_bounded_package_checks"
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        (destination / "xlsx-boundary-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
