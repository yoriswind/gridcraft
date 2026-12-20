use craft_html::{Lexer, Options, Tag, Token};

fn cells(html: &str) -> Vec<Tag<'_>> {
    Lexer::with_html_text(html, Options::default())
        .filter_map(|token| match token {
            Token::Start(tag) if tag.name == "td" => Some(tag),
            _ => None,
        })
        .collect()
}

#[test]
fn pinned_lexer_characterizes_gridcraft_cell_attributes() {
    let cells = cells(include_str!("gridcraft_5224_attributes.html"));
    assert_eq!(cells.len(), 12, "title and textarea examples are emitted as text");
    assert_eq!(cells[0].raw_attr("x:num"), Some("42"));
    assert_eq!(cells[0].raw_attr("colspan"), Some("2"));
    assert_eq!(cells[0].raw_attr("rowspan"), Some("2"));
    assert_eq!(cells[3].attrs.len(), 64);
    for name in ["x:num", "colspan", "rowspan"] {
        assert_eq!(cells[3].raw_attr(name), None);
    }
    for cell in [&cells[6], &cells[7]] {
        assert_eq!(cell.raw_attr("x:num"), Some(""));
        assert_eq!(cell.raw_attr("sdval"), Some("17"));
    }
    assert_eq!(cells[9].raw_attr("x:num"), Some("&#52;2"));
    assert_eq!(cells[9].attr("x:num").as_deref(), Some("42"));
    println!(
        "The pinned lexer retained 64 attributes and omitted late numeric and span fields. A valueless and explicitly empty x:num had the same raw result."
    );
}

#[test]
fn pinned_lexer_characterizes_annotation_encoding_at_the_attribute_bound() {
    let filler: String = (1..=64).map(|n| format!(" data-field-{n}=x")).collect();
    let example = "<textarea><table><tr><td>Example</td></tr></table></textarea>";
    let early = format!(r#"<math><annotation-xml encoding="text/html"{filler}>{example}</annotation-xml></math>"#);
    let late = format!(r#"<math><annotation-xml{filler} encoding="text/html">{example}</annotation-xml></math>"#);
    assert!(cells(&early).is_empty(), "the early annotation encoding switches textarea to HTML text handling");
    assert_eq!(cells(&late).len(), 1, "the same encoding beyond the retention limit does not switch the lexer context");
    println!("MathML annotation encoding changed textarea handling only when the lexer retained the encoding attribute.");
}
