"""Generate private #5330 fixtures from synthetic data.

The worksheet, checked VML control and hidden DrawingML link follow the
in-repository control_drawings test. No external or proprietary sample is used.
Runs here verify fixture structure only. They do not execute the GridCraft check.
"""

import argparse
import base64
import hashlib
import json
from pathlib import Path
import random
import xml.etree.ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


SHEET = "xl/worksheets/sheet1.xml"
DRAWING = "xl/drawings/drawing1.xml"
SHEET_RELS = "xl/worksheets/_rels/sheet1.xml.rels"
MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
X14 = "http://schemas.microsoft.com/office/spreadsheetml/2009/9/main"
XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
DRAWML = "http://schemas.openxmlformats.org/drawingml/2006/main"
A14 = "http://schemas.microsoft.com/office/drawing/2010/main"
COMPAT_URI = "{63B3BB69-23CF-44E3-9099-C40C66FF867C}"
CONTROL_ID = "_x0000_s1025"
CAP = 64 * 1024 * 1024
LOADER_CAP = 512 * 1024 * 1024
CASES = ("retained-utf8", "retained-utf16le", "lost-link", "incomplete")


def entry(name):
    info = ZipInfo(name, (1980, 1, 1, 0, 0, 0))
    info.compress_type = ZIP_DEFLATED
    return info


def relationships(*items):
    links = "".join(
        f'<Relationship Id="{key}" Type="{REL}/{kind}" Target="{target}"/>'
        for key, kind, target in items
    )
    return f'<Relationships xmlns="{PKG_REL}">{links}</Relationships>'


def drawing(linked):
    compatibility = ""
    if linked:
        compatibility = (
            f'<a:extLst><a:ext uri="{COMPAT_URI}">'
            f'<shapeExt:compatExt spid="{CONTROL_ID}"/>'
            '</a:ext></a:extLst>'
        )
    return (
        f'<xdr:wsDr xmlns:xdr="{XDR}" xmlns:a="{DRAWML}" xmlns:mc="{MC}">'
        f'<mc:AlternateContent><mc:Choice xmlns:shapeExt="{A14}" Requires="shapeExt">'
        '<xdr:twoCellAnchor>'
        '<xdr:from><xdr:col>1</xdr:col><xdr:colOff>0</xdr:colOff>'
        '<xdr:row>0</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:from>'
        '<xdr:to><xdr:col>2</xdr:col><xdr:colOff>0</xdr:colOff>'
        '<xdr:row>1</xdr:row><xdr:rowOff>0</xdr:rowOff></xdr:to>'
        '<xdr:sp><xdr:nvSpPr><xdr:cNvPr id="1025" name="Synthetic control" hidden="1">'
        f'{compatibility}</xdr:cNvPr><xdr:cNvSpPr txBox="1"/></xdr:nvSpPr>'
        '<xdr:spPr><a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        '<a:noFill/></xdr:spPr></xdr:sp><xdr:clientData/>'
        '</xdr:twoCellAnchor></mc:Choice></mc:AlternateContent></xdr:wsDr>'
    )


def package_parts(linked):
    return {
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="vml" ContentType="application/vnd.openxmlformats-officedocument.vmlDrawing"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f'<Override PartName="/{SHEET}" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            f'<Override PartName="/{DRAWING}" '
            'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>'
            '<Override PartName="/xl/ctrlProps/control.xml" '
            'ContentType="application/vnd.ms-excel.controlproperties+xml"/>'
            '</Types>'
        ),
        "_rels/.rels": relationships(("rBook", "officeDocument", "xl/workbook.xml")),
        "xl/_rels/workbook.xml.rels": relationships(("rSheet", "worksheet", "worksheets/sheet1.xml")),
        "xl/workbook.xml": (
            f'<workbook xmlns="{MAIN}" xmlns:r="{REL}"><sheets>'
            '<sheet name="Sheet1" sheetId="1" r:id="rSheet"/></sheets></workbook>'
        ),
        SHEET_RELS: relationships(
            ("rDrawing", "drawing", "../drawings/drawing1.xml"),
            ("rVml", "vmlDrawing", "../drawings/control.vml"),
            ("rProps", "ctrlProp", "../ctrlProps/control.xml"),
        ),
        "xl/ctrlProps/control.xml": f'<formControlPr xmlns="{X14}" objectType="CheckBox" checked="Checked"/>',
        "xl/drawings/control.vml": (
            '<xml xmlns:v="urn:schemas-microsoft-com:vml" xmlns:x="urn:schemas-microsoft-com:office:excel">'
            f'<v:shape id="{CONTROL_ID}"><x:ClientData ObjectType="Checkbox">'
            '<x:Checked>1</x:Checked></x:ClientData></v:shape></xml>'
        ),
        DRAWING: drawing(linked),
    }


def write_sheet(out, encoding, complete):
    declaration = "UTF-16" if encoding == "utf-16le" else "UTF-8"
    header = (
        f'<?xml version="1.0" encoding="{declaration}"?>'
        f'<worksheet xmlns="{MAIN}" xmlns:r="{REL}" xmlns:mc="{MC}"><sheetData>'
    )
    tail = (
        '</sheetData><drawing r:id="rDrawing"/><legacyDrawing r:id="rVml"/>'
        f'<mc:AlternateContent><mc:Choice xmlns:sheetExt="{X14}" Requires="sheetExt">'
        '<controls><mc:AlternateContent><mc:Choice Requires="sheetExt">'
        '<control shapeId="1025" r:id="rProps"/>'
        '</mc:Choice><mc:Fallback><control shapeId="1025" r:id="rProps"/></mc:Fallback>'
        '</mc:AlternateContent></controls></mc:Choice></mc:AlternateContent>'
    )
    out.write(header.encode(encoding))
    generated = random.Random(5330)
    # Each cell contains a bounded synthetic string. All variants write the same rows.
    # The UTF-8 file is just above 64 MiB, and UTF-16LE roughly doubles the original bytes.
    row = 0
    utf8_length = len(header.encode("utf-8"))
    while utf8_length <= CAP:
        row += 1
        pattern = base64.b64encode(generated.randbytes(288)).decode("ascii")
        xml = (
            f'<row r="{row}"><c r="A{row}" t="inlineStr"><is>'
            f'<t>Résumé {row}: {pattern * 10}</t></is></c></row>'
        )
        out.write(xml.encode(encoding))
        utf8_length += len(xml.encode("utf-8"))
    # Incomplete input retains valid control metadata; only the final closing tag changes.
    out.write((tail + ("</worksheet>" if complete else "</broken>")).encode(encoding))
    return row


def generate(path, case):
    encoding = "utf-16le" if case == "retained-utf16le" else "utf-8"
    with ZipFile(path, "x") as workbook:
        for name, xml in package_parts(case != "lost-link").items():
            workbook.writestr(entry(name), xml.encode("utf-8"))
        with workbook.open(entry(SHEET), "w") as data:
            rows = write_sheet(data, encoding, case != "incomplete")
    return rows


def inspect(path, case, expected_rows):
    with ZipFile(path) as workbook:
        sheet = workbook.getinfo(SHEET)
        if not CAP < sheet.file_size < LOADER_CAP:
            raise ValueError(f"Fixture sheet is outside the intended byte range: {sheet.file_size}")
        if workbook.testzip() is not None:
            raise ValueError(f"Invalid ZIP CRC: {path.name}")
        with workbook.open(SHEET) as data:
            first = data.read(4)
        if case == "retained-utf16le" and first != b"<\x00?\x00":
            raise ValueError("The UTF-16LE fixture must start without a BOM")

        # With an incremental parser, worksheet verification stays independent
        # of GridCraft and doesn't require loading the sheet into memory.
        parser = ET.XMLPullParser(events=("end",))
        rows = 0
        malformed = False
        try:
            with workbook.open(SHEET) as data:
                while block := data.read(128 * 1024):
                    parser.feed(block)
                    for _, element in parser.read_events():
                        if element.tag == f"{{{MAIN}}}row":
                            rows += 1
                            element.clear()
                parser.close()
        except ET.ParseError:
            malformed = True
        if rows != expected_rows or malformed != (case == "incomplete"):
            raise ValueError(f"Unexpected worksheet parse profile: {case}, {rows}, {malformed}")

        links = ET.fromstring(workbook.read(SHEET_RELS))
        if {item.attrib["Id"] for item in links} != {"rDrawing", "rVml", "rProps"}:
            raise ValueError("The worksheet relationships changed")
        ext = ET.fromstring(workbook.read(DRAWING)).find(f".//{{{A14}}}compatExt")
        link = None if ext is None else ext.get("spid")
        if link != (None if case == "lost-link" else CONTROL_ID):
            raise ValueError(f"Unexpected hidden control link: {case}: {link}")
    with path.open("rb") as data:
        sha256 = hashlib.file_digest(data, "sha256").hexdigest()
    return {
        "case": case,
        "worksheet_bytes": sheet.file_size,
        "zip_bytes": path.stat().st_size,
        "rows": rows,
        "worksheet_well_formed": not malformed,
        "drawing_control_link": link,
        "sha256": sha256,
    }


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("output_dir", type=Path, help="Existing directory for the generated workbooks")
    args.add_argument("--case", choices=CASES, action="append", help="Repeat to select cases; default: all")
    options = args.parse_args()
    destination = options.output_dir.resolve(strict=True)
    for case in dict.fromkeys(options.case or CASES):
        path = destination / f"5330-{case}.xlsx"
        rows = generate(path, case)
        print(json.dumps(inspect(path, case, rows), sort_keys=True))


if __name__ == "__main__":
    main()
