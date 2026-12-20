"""Observe the unmodified GridCraft CLI below and above its XLSX inspection limit."""

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

import fixtures


SOURCE = "55ee4707caea4c8487ca9c0291fd826ebcaada66"
TREE = "7a2b6c84c8b812c5b9034a88b3c5295136b5b17b"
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


def observe(binary, directory, name, target_bytes, properties_parts):
    path = directory / f"{name}.xlsx"
    with patch.object(fixtures, "CAP", target_bytes), patch.object(fixtures, "package_parts", properties_parts):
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
        for observed in (small, large, attributes_only):
            assert observed["opened"] and observed["round_trip_error"] is None
            assert observed["fixture"]["drawing_control_link"] == fixtures.CONTROL_ID
        assert small["fixture"]["worksheet_bytes"] < fixtures.CAP < large["fixture"]["worksheet_bytes"]
        assert small["exit"] in (0, 1) and large["exit"] == 1
        assert not any(INCOMPLETE in line for line in small["control_link_diagnostics"])
        assert any(INCOMPLETE in line for line in large["control_link_diagnostics"])
        assert not any(LOST in line for line in large["control_link_diagnostics"])
        assert attributes_only["fixture"]["worksheet_bytes"] == large["fixture"]["worksheet_bytes"]
        assert attributes_only["exit"] == 0 and not attributes_only["control_link_diagnostics"]
        report["status"] = "verified_incomplete_inspection_at_boundary"
    except Exception as error:
        report["error"] = str(error)
        raise
    finally:
        (destination / "xlsx-boundary-report.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
