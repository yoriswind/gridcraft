//! Headless XLSX callers can use saved values while leaving original formulas in the file.

use std::sync::Arc;

use gridcraft_calc::{Calc, SavedFormulaReason};
use gridcraft_core::{CellRef, Value};
use gridcraft_model::{CalcMode, Cell, DefinedName, Formula, Preserved, PreservedPart, PreservedRel, PreservedXml, Workbook};
use gridcraft_xlsx::{read_xlsx, write_xlsx};

#[test]
fn unavailable_saved_formulas_survive_headless_edit_and_xlsx_reopen() {
    let input = CellRef::new(0, 0);
    let linked = CellRef::new(0, 1);
    let addin = CellRef::new(1, 1);
    let output = CellRef::new(0, 2);
    let mut source = Workbook::new();
    let sheet = source.sheet_mut(0).unwrap();
    sheet.set_value(input, Value::Number(2.0));
    sheet.cells.set(linked, Cell { value: Value::Number(40.0), ..Cell::formula(Formula::new("=INDEX([1]Output!$K$4:$K$99,A1)")) });
    sheet.cells.set(addin, Cell { value: Value::text("old saved text"), ..Cell::formula(Formula::new("=_xll.Absent(A1)")) });
    sheet.cells.set(output, Cell::formula(Formula::new("=B1+A1")));

    source.preserved = Some(external_workbook());
    let (mut wb, _) = read_xlsx(&write_xlsx(&source).unwrap()).unwrap();
    let sheet = wb.sheet(0).unwrap();
    let linked_formula = sheet.cell(linked).unwrap().formula.as_ref().unwrap().text.clone();
    let addin_formula = sheet.cell(addin).unwrap().formula.as_ref().unwrap().text.clone();
    assert!(linked_formula.contains("[1]Output"));
    assert!(addin_formula.to_ascii_lowercase().contains("_xll.absent"));

    let mut calc = Calc::new();
    assert_eq!(
        calc.recalc_all_with_saved_unavailable(&mut wb),
        [((0, linked), SavedFormulaReason::ExternalWorkbook), ((0, addin), SavedFormulaReason::UnknownFunction)]
    );
    assert_eq!(wb.sheet(0).unwrap().value(output), Value::Number(42.0));
    wb.sheet_mut(0).unwrap().set_value(input, Value::Number(4.0));
    calc.cells_changed(&mut wb, &[(0, input)]);
    assert_eq!(wb.sheet(0).unwrap().value(output), Value::Number(44.0));

    let (reopened, _) = read_xlsx(&write_xlsx(&wb).unwrap()).unwrap();
    let sheet = reopened.sheet(0).unwrap();
    assert_eq!(sheet.value(output), Value::Number(44.0));
    assert_eq!(sheet.value(linked), Value::Number(40.0));
    assert_eq!(sheet.value(addin), Value::text("old saved text"));
    assert_eq!(sheet.cell(linked).unwrap().formula.as_ref().unwrap().text, linked_formula);
    assert_eq!(sheet.cell(addin).unwrap().formula.as_ref().unwrap().text, addin_formula);
    assert!(reopened.preserved.as_ref().unwrap().rels.iter().any(|relation| relation.rel_type.ends_with("/externalLink")));
}

fn external_workbook() -> Arc<Preserved> {
    const REL: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
    const PART: &str = "xl/externalLinks/externalLink1.xml";
    Arc::new(Preserved {
        rels: vec![PreservedRel { id: "rId8".into(), rel_type: format!("{REL}/externalLink"), target: PART.into(), external: false }],
        parts: vec![PreservedPart {
            name: PART.into(),
            content_type: "application/vnd.openxmlformats-officedocument.spreadsheetml.externalLink+xml".into(),
            data: Arc::from(
                format!(
                    r#"<externalLink xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{REL}"><externalBook r:id="rId1"><sheetNames><sheetName val="Output"/></sheetNames></externalBook></externalLink>"#
                ).into_bytes(),
            ),
            rels: vec![PreservedRel {
                id: "rId1".into(),
                rel_type: format!("{REL}/externalLinkPath"),
                target: "file:///nonexistent/FormulaSource.xlsx".into(),
                external: true,
            }],
            ..PreservedPart::default()
        }],
        elements: vec![PreservedXml {
            slot: "externalReferences".into(),
            xml: format!(r#"<externalReferences xmlns:r="{REL}"><externalReference r:id="rId8"/></externalReferences>"#),
        }],
        ..Preserved::default()
    })
}

#[test]
fn literal_if_with_a_skipped_external_workbook_recalculates_after_xlsx_open() {
    let at = |address| CellRef::parse(address).unwrap();
    let mut source = Workbook::new();
    source.calc.mode = CalcMode::Manual;
    source.preserved = Some(external_workbook());
    let sheet = source.sheet_mut(0).unwrap();
    sheet.set_value(at("A1"), Value::Number(4.0));
    for (address, formula, cache) in [
        ("B1", "=IF(FALSE,'[1]Output'!A1,A1)", 4.0),
        ("C1", "=IF(TRUE,'[1]Output'!A1,A1)", 12.0),
        ("D1", "=IF(TRUE,A1,'[1]Output'!A1)", 4.0),
        ("E1", "=IF(FALSE,'[1]Output'!A1,AddInFunction(A1))", 25.0),
    ] {
        sheet.cells.set(at(address), Cell { value: Value::Number(cache), ..Cell::formula(Formula::new(formula)) });
    }
    // Manual calculation lets the input change while the file still holds the older formula results.
    sheet.set_value(at("A1"), Value::Number(7.0));
    let (mut wb, _) = read_xlsx(&write_xlsx(&source).unwrap()).unwrap();
    let value = |book: &Workbook, address| book.sheet(0).unwrap().value(at(address));
    assert_eq!(wb.calc.mode, CalcMode::Manual);
    assert_eq!(value(&wb, "A1"), Value::Number(7.0));
    assert_eq!(value(&wb, "B1"), Value::Number(4.0));
    let formula = wb.sheet(0).unwrap().cell(at("B1")).unwrap().formula.as_ref().unwrap();
    assert!(formula.text.contains("[1]Output") && formula.with_expr(|_| ()).is_some());

    let mut ordinary = wb.clone();
    Calc::new().recalc_all(&mut ordinary);
    assert_eq!(value(&ordinary, "B1"), Value::Number(7.0));

    let mut calc = Calc::new();
    let retained = calc.recalc_all_with_saved_unavailable(&mut wb);
    assert_eq!(value(&wb, "B1"), Value::Number(7.0), "the skipped external workbook must not retain B1's stale result");
    assert_eq!(value(&wb, "C1"), Value::Number(12.0));
    assert_eq!(value(&wb, "D1"), Value::Number(7.0));
    assert_eq!(value(&wb, "E1"), Value::Number(25.0));
    assert_eq!(retained, [((0, at("C1")), SavedFormulaReason::ExternalWorkbook), ((0, at("E1")), SavedFormulaReason::UnknownFunction)]);

    wb.sheet_mut(0).unwrap().set_value(at("A1"), Value::Number(9.0));
    calc.cells_changed(&mut wb, &[(0, at("A1"))]);
    assert_eq!(value(&wb, "B1"), Value::Number(7.0), "manual calculation waits for recalculation");
    calc.recalc_all(&mut wb);
    assert_eq!(value(&wb, "B1"), Value::Number(9.0));
    assert_eq!(value(&wb, "C1"), Value::Number(12.0));
    assert_eq!(value(&wb, "D1"), Value::Number(9.0));

    wb.names.push(DefinedName { name: "AddInFunction".into(), scope: None, formula: "LAMBDA(x,19)".into(), comment: String::new(), hidden: false });
    calc.recalc_all(&mut wb);
    assert_eq!(value(&wb, "E1"), Value::Number(19.0), "the selected missing function is now available");

    wb.calc.mode = CalcMode::Automatic;
    wb.sheet_mut(0).unwrap().set_value(at("A1"), Value::Number(11.0));
    calc.cells_changed(&mut wb, &[(0, at("A1"))]);
    assert_eq!(value(&wb, "B1"), Value::Number(11.0));
    assert_eq!(value(&wb, "C1"), Value::Number(12.0));
    assert_eq!(value(&wb, "D1"), Value::Number(11.0));

    let (reopened, _) = read_xlsx(&write_xlsx(&wb).unwrap()).unwrap();
    let formula = reopened.sheet(0).unwrap().cell(at("B1")).unwrap().formula.as_ref().unwrap();
    assert!(formula.text.contains("[1]Output"));
    assert!(reopened.preserved.as_ref().unwrap().rels.iter().any(|relation| relation.rel_type.ends_with("/externalLink")));
}
