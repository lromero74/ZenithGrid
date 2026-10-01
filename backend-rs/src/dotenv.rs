//! `.env` reader compatible with python-dotenv (what pydantic-settings uses),
//! so the Rust backend reads the exact values the Python backend sees.
//!
//! Semantics mirrored: `export ` prefix, `#` comments, inline ` #` comments on
//! unquoted values, single quotes (literal, multi-line), double quotes
//! (escapes `\n \t \r \\ \" \'`, multi-line), whitespace trimming. Malformed
//! lines are skipped like python-dotenv does. Errors and logs NEVER include
//! values: `.env` holds private keys.

use std::collections::BTreeMap;

pub fn parse(src: &str) -> (BTreeMap<String, String>, Vec<usize>) {
    let mut out = BTreeMap::new();
    let mut skipped = Vec::new();
    let chars: Vec<char> = src.chars().collect();
    let mut i = 0;
    let mut line = 1;
    while i < chars.len() {
        let start_line = line;
        // Skip leading whitespace and blank lines.
        while i < chars.len() && (chars[i] == ' ' || chars[i] == '\t') {
            i += 1;
        }
        if i >= chars.len() {
            break;
        }
        if chars[i] == '\n' {
            i += 1;
            line += 1;
            continue;
        }
        if chars[i] == '#' {
            skip_to_eol(&chars, &mut i, &mut line);
            continue;
        }
        let rest: String = chars[i..chars.len().min(i + 7)].iter().collect();
        if rest.starts_with("export ") {
            i += 7;
            while i < chars.len() && chars[i] == ' ' {
                i += 1;
            }
        }
        let key_start = i;
        while i < chars.len()
            && (chars[i].is_ascii_alphanumeric() || matches!(chars[i], '_' | '.' | '-'))
        {
            i += 1;
        }
        let key: String = chars[key_start..i].iter().collect();
        while i < chars.len() && (chars[i] == ' ' || chars[i] == '\t') {
            i += 1;
        }
        if key.is_empty() || i >= chars.len() || chars[i] != '=' {
            skipped.push(start_line);
            skip_to_eol(&chars, &mut i, &mut line);
            continue;
        }
        i += 1; // '='
        while i < chars.len() && (chars[i] == ' ' || chars[i] == '\t') {
            i += 1;
        }
        let value = match chars.get(i) {
            Some('\'') | Some('"') => {
                let quote = chars[i];
                i += 1;
                let mut v = String::new();
                let mut closed = false;
                while i < chars.len() {
                    let c = chars[i];
                    if c == '\n' {
                        line += 1;
                    }
                    if quote == '"' && c == '\\' && i + 1 < chars.len() {
                        let n = chars[i + 1];
                        match n {
                            'n' => v.push('\n'),
                            't' => v.push('\t'),
                            'r' => v.push('\r'),
                            '\\' | '"' | '\'' => v.push(n),
                            other => {
                                v.push('\\');
                                v.push(other);
                            }
                        }
                        i += 2;
                        continue;
                    }
                    if quote == '\''
                        && c == '\\'
                        && i + 1 < chars.len()
                        && matches!(chars[i + 1], '\\' | '\'')
                    {
                        v.push(chars[i + 1]);
                        i += 2;
                        continue;
                    }
                    if c == quote {
                        closed = true;
                        i += 1;
                        break;
                    }
                    v.push(c);
                    i += 1;
                }
                if !closed {
                    skipped.push(start_line);
                    continue;
                }
                // Anything after the closing quote must be a comment/blank.
                skip_to_eol(&chars, &mut i, &mut line);
                v
            }
            _ => {
                let vstart = i;
                while i < chars.len() && chars[i] != '\n' {
                    if chars[i] == '#'
                        && i > vstart
                        && (chars[i - 1] == ' ' || chars[i - 1] == '\t')
                    {
                        break;
                    }
                    i += 1;
                }
                let v: String = chars[vstart..i].iter().collect();
                skip_to_eol(&chars, &mut i, &mut line);
                v.trim_end().to_string()
            }
        };
        out.insert(key, value);
    }
    (out, skipped)
}

fn skip_to_eol(chars: &[char], i: &mut usize, line: &mut usize) {
    while *i < chars.len() && chars[*i] != '\n' {
        *i += 1;
    }
    if *i < chars.len() {
        *i += 1;
        *line += 1;
    }
}

/// Load a `.env` file into the process environment without overriding
/// variables that are already set (pydantic-settings precedence).
pub fn load_file(path: &str) -> anyhow::Result<()> {
    let src = std::fs::read_to_string(path)
        .map_err(|e| anyhow::anyhow!("reading {path}: {}", e.kind()))?;
    let (vars, skipped) = parse(&src);
    for line in skipped {
        tracing::warn!("{path}: could not parse statement starting at line {line} (skipped)");
    }
    for (k, v) in vars {
        if std::env::var_os(&k).is_none() {
            // SAFETY: called once at startup before any other threads exist.
            unsafe { std::env::set_var(k, v) };
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::parse;

    fn get(src: &str, k: &str) -> Option<String> {
        parse(src).0.get(k).cloned()
    }

    #[test]
    fn plain_values_comments_and_export() {
        let src = "# c\nA=1\nexport B = two # note\nC=x#y\n\nD=\n";
        assert_eq!(get(src, "A").as_deref(), Some("1"));
        assert_eq!(get(src, "B").as_deref(), Some("two"));
        assert_eq!(get(src, "C").as_deref(), Some("x#y"));
        assert_eq!(get(src, "D").as_deref(), Some(""));
    }

    #[test]
    fn multiline_double_quoted_key_survives() {
        let src = "K=\"-----BEGIN EC PRIVATE KEY-----\nAAA\nBBB\n-----END EC PRIVATE KEY-----\n\"\nNEXT=ok\n";
        assert_eq!(
            get(src, "K").as_deref(),
            Some("-----BEGIN EC PRIVATE KEY-----\nAAA\nBBB\n-----END EC PRIVATE KEY-----\n")
        );
        assert_eq!(get(src, "NEXT").as_deref(), Some("ok"));
    }

    #[test]
    fn double_quote_escapes_and_single_quote_literals() {
        let src = "A=\"line1\\nline2 \\\"q\\\"\"\nB='raw\\n'\n";
        assert_eq!(get(src, "A").as_deref(), Some("line1\nline2 \"q\""));
        assert_eq!(get(src, "B").as_deref(), Some("raw\\n"));
    }

    #[test]
    fn malformed_lines_are_skipped_by_number_only() {
        let (vars, skipped) =
            parse("GOOD=1\nthis is not a statement\nALSO=2\nBAD=\"unterminated\n");
        assert_eq!(vars.get("GOOD").map(String::as_str), Some("1"));
        assert_eq!(vars.get("ALSO").map(String::as_str), Some("2"));
        assert_eq!(skipped, vec![2, 4]);
    }
}
