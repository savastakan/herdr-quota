use std::collections::HashMap;

use chrono::{Local, TimeZone};

use crate::quota::{Provider, QuotaValue};
use crate::util::now_secs;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Color {
    None,
    Green,
    Yellow,
    Red,
    Cyan,
    Dim,
}

#[derive(Debug, Clone, Default)]
pub struct DashboardValues {
    pub providers: HashMap<Provider, QuotaValue>,
    pub system: Vec<(String, String)>,
    pub slurm: Option<String>,
    pub cuda: Option<HashMap<String, String>>,
    pub arf: Option<HashMap<String, String>>,
}

pub fn remaining_at(reset: Option<f64>, now: f64) -> String {
    let Some(reset) = reset else {
        return String::new();
    };
    let m = ((reset - now) / 60.0).max(0.0) as u64;
    if m >= 1440 {
        format!("{}d {}h", m / 1440, (m / 60) % 24)
    } else {
        format!("{}h {:02}m", m / 60, m % 60)
    }
}

pub fn reset_text_at(reset: Option<f64>, countdown: bool, now: f64) -> String {
    let Some(reset) = reset else {
        return String::new();
    };
    let secs = reset as i64;
    let Some(when) = Local.timestamp_opt(secs, 0).single() else {
        return String::new();
    };
    let at = if reset - now >= 86400.0 {
        format!("{}{} {:02}:{:02}", when.format("%-d"), when.format("%b"), when.format("%H"), when.format("%M"))
    } else {
        format!("{}", when.format("%H:%M"))
    };
    if countdown {
        format!("/{}({at})", remaining_at(Some(reset), now).replace(' ', ""))
    } else {
        format!("/{at}")
    }
}

fn short_window_key(label: &str) -> String {
    let base = label.trim_end_matches('*');
    let star = if label.ends_with('*') { "*" } else { "" };
    let key = match base {
        "30d" => "M",
        other => &other[..other.len().min(1)],
    };
    format!("{key}{star}")
}

fn truncate_chars(s: &str, width: usize) -> String {
    s.chars().take(width).collect()
}

pub fn quota_line_at(values: &HashMap<Provider, QuotaValue>, width: usize, now: f64) -> String {
    // Modes:
    // 0: countdown + reset, full names
    // 1: reset, full names
    // 2: shared resets once, full names
    // 3: shared resets once, short names (Cl, Co, Ge, Go)
    // 4: no resets, full names
    // 5: no resets, short errors, full names
    // 6: no resets, short errors, short names
    // 7: everything abbreviated (short names + 1-char window keys)
    let mut last_line = String::new();
    for mode in 0..=7 {
        let mut parts = Vec::with_capacity(Provider::ALL.len());
        for provider in Provider::ALL {
            let title = if matches!(mode, 3 | 6 | 7) {
                provider.short_name()
            } else {
                provider.display_name()
            };
            let data = values.get(&provider);
            match data {
                None => {
                    parts.push(format!("{title} …"));
                }
                Some(QuotaValue::Message(msg)) => {
                    let short = if msg == "Verify: agy usage" {
                        "verify"
                    } else if msg == "…" {
                        "…"
                    } else {
                        "n/a"
                    };
                    let shown = if mode < 5 { msg.as_str() } else { short };
                    parts.push(format!("{title} {shown}"));
                }
                Some(QuotaValue::Rows(rows)) => {
                    let mut windows = Vec::new();
                    if provider == Provider::Claude
                        && !rows
                            .iter()
                            .any(|(lbl, _, _)| lbl.trim_end_matches('*').ends_with("5h"))
                    {
                        windows.push(if mode < 7 { "5h:n/a" } else { "5:?" }.to_string());
                    }
                    let mut shown_reset: Option<f64> = None;
                    for (label, pct, reset) in rows {
                        let key = if mode < 7 {
                            label.clone()
                        } else {
                            short_window_key(label)
                        };
                        let Some(pct_val) = pct else {
                            windows.push(if mode < 7 {
                                format!("{key}:n/a")
                            } else {
                                format!("{key}:?")
                            });
                            continue;
                        };
                        let shared = mode > 1
                            && reset.is_some()
                            && shown_reset.is_some()
                            && (reset.unwrap() - shown_reset.unwrap()).abs() < 60.0;
                        let timer = if mode > 3 || shared {
                            String::new()
                        } else {
                            reset_text_at(*reset, mode == 0, now)
                        };
                        shown_reset = *reset;
                        windows.push(format!("{key}:{pct_val:.0}%{timer}"));
                    }
                    parts.push(format!("{title} {}", windows.join(" ")));
                }
            }
        }
        let line = parts.join(" | ");
        if line.chars().count() <= width {
            return line;
        }
        last_line = line;
    }
    truncate_chars(&last_line, width)
}

pub fn quota_line(values: &HashMap<Provider, QuotaValue>, width: usize) -> String {
    quota_line_at(values, width, now_secs())
}

pub fn status_line(values: &DashboardValues, width: usize) -> String {
    let mut parts: Vec<String> = Vec::new();

    if values.cuda.is_some() || values.arf.is_some() {
        let mut nodes: HashMap<&str, &str> = HashMap::new();
        if let Some(ref map) = values.cuda {
            for (k, v) in map {
                nodes.insert(k.as_str(), v.as_str());
            }
        }
        if let Some(ref map) = values.arf {
            for (k, v) in map {
                nodes.insert(k.as_str(), v.as_str());
            }
        }
        let mut truba_parts = vec!["TRUBA".to_string()];
        for model in ["H200", "H100", "A100", "V100", "P100"] {
            if model == "A100" && !nodes.contains_key(model) {
                continue;
            }
            let part = format!("{model}:{}", nodes.get(model).copied().unwrap_or("?"));
            let candidate_len = truba_parts.iter().map(|p| p.chars().count()).sum::<usize>()
                + truba_parts.len()
                + part.chars().count();
            if candidate_len <= width {
                truba_parts.push(part);
            }
        }
        parts.push(truncate_chars(&truba_parts.join(" "), width));
    }

    let default_sys = vec![(String::new(), "Loading…".to_string())];
    let sys_rows = if values.system.is_empty() {
        &default_sys
    } else {
        &values.system
    };

    for (label, value) in sys_rows {
        let actual_val = if label == "Jobs" {
            values.slurm.as_deref().unwrap_or("…")
        } else {
            value.as_str()
        };
        let mut part = format!("{label} {actual_val}").trim().to_string();
        if part.chars().count() > 24 {
            part = format!("{}…", truncate_chars(&part, 23));
        }
        let candidate_len = parts.iter().map(|p| p.chars().count()).sum::<usize>()
            + parts.len()
            + part.chars().count();
        if candidate_len <= width {
            parts.push(part);
        }
    }

    let spaced = parts.join(" | ");
    if spaced.chars().count() <= width {
        spaced
    } else {
        parts.join(" ")
    }
}

pub fn token_color(token: &str) -> Color {
    if let Some(num_str) = token.strip_suffix('%') {
        if let Ok(used) = num_str.parse::<u32>() {
            return if used >= 90 {
                Color::Red
            } else if used >= 70 {
                Color::Yellow
            } else {
                Color::Green
            };
        }
    }
    if let Some((a, b)) = token.split_once('/') {
        if !a.is_empty()
            && !b.is_empty()
            && a.bytes().all(|c| c.is_ascii_digit())
            && b.bytes().all(|c| c.is_ascii_digit())
        {
            return if a.parse::<u32>().unwrap_or(0) > 0 {
                Color::Green
            } else {
                Color::Red
            };
        }
    }
    match token {
        "working" | "running" | "done" => Color::Green,
        "blocked" | "pending" | "unknown" | "n/a" | "?" => Color::Yellow,
        "|" => Color::Dim,
        "…" | "idle" => Color::None,
        "Claude" | "Codex" | "Gemini" | "OpenCode" | "Go" | "Cl" | "Co" | "Ge" | "Fable"
        | "TRUBA" | "CPU" | "RAM" | "Disk" | "Jobs" | "Load" | "F" | "M" => Color::Cyan,
        _ => Color::None,
    }
}

fn is_word_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

pub fn render_ansi_line(line: &str, use_colors: bool) -> String {
    let clean: String = line
        .chars()
        .map(|c| if c.is_control() { ' ' } else { c })
        .collect();
    if !use_colors {
        return clean;
    }

    let bytes = clean.as_bytes();
    let len = bytes.len();
    let mut out = String::with_capacity(clean.len() + 64);
    let mut i = 0;

    while i < len {
        // Check single special chars: | ? …
        if bytes[i] == b'|' {
            out.push_str("\x1b[2m|\x1b[0m");
            i += 1;
            continue;
        }
        if bytes[i] == b'?' {
            out.push_str("\x1b[1;33m?\x1b[0m");
            i += 1;
            continue;
        }

        // Check percentage: \d+%
        if bytes[i].is_ascii_digit() {
            let start = i;
            while i < len && bytes[i].is_ascii_digit() {
                i += 1;
            }
            if i < len && bytes[i] == b'%' {
                i += 1;
                let tok = &clean[start..i];
                push_colored(&mut out, tok, token_color(tok));
                continue;
            }
            // Check ratio: \d+/\d+
            if i < len && bytes[i] == b'/' {
                let slash = i;
                let mut j = i + 1;
                while j < len && bytes[j].is_ascii_digit() {
                    j += 1;
                }
                if j > slash + 1 && (j == len || !bytes[j].is_ascii_alphabetic()) {
                    let tok = &clean[start..j];
                    push_colored(&mut out, tok, token_color(tok));
                    i = j;
                    continue;
                }
            }
            out.push_str(&clean[start..i]);
            continue;
        }

        // Check n/a word
        if clean[i..].starts_with("n/a")
            && (i == 0 || !is_word_byte(bytes[i - 1]))
            && (i + 3 == len || !is_word_byte(bytes[i + 3]))
        {
            push_colored(&mut out, "n/a", Color::Yellow);
            i += 3;
            continue;
        }

        // Check ASCII word token
        if bytes[i].is_ascii_alphabetic() {
            let start = i;
            let prev_word = i > 0 && is_word_byte(bytes[i - 1]);
            while i < len && bytes[i].is_ascii_alphabetic() {
                i += 1;
            }
            let next_word = i < len && is_word_byte(bytes[i]);
            let tok = &clean[start..i];
            if !prev_word && !next_word {
                let color = token_color(tok);
                if color != Color::None {
                    push_colored(&mut out, tok, color);
                    continue;
                }
            }
            out.push_str(tok);
            continue;
        }

        // Ordinary UTF-8 char
        let ch = clean[i..].chars().next().unwrap();
        out.push(ch);
        i += ch.len_utf8();
    }

    out
}

fn push_colored(out: &mut String, text: &str, color: Color) {
    let code = match color {
        Color::Green => "\x1b[1;32m",
        Color::Yellow => "\x1b[1;33m",
        Color::Red => "\x1b[1;31m",
        Color::Cyan => "\x1b[1;36m",
        Color::Dim => "\x1b[2m",
        Color::None => {
            out.push_str(text);
            return;
        }
    };
    out.push_str(code);
    out.push_str(text);
    out.push_str("\x1b[0m");
}

#[cfg(test)]
mod tests {
    use super::*;
    use chrono::NaiveDate;

    fn local_ts(y: i32, m: u32, d: u32, hh: u32, mm: u32) -> f64 {
        let naive = NaiveDate::from_ymd_opt(y, m, d)
            .unwrap()
            .and_hms_opt(hh, mm, 0)
            .unwrap();
        Local.from_local_datetime(&naive).unwrap().timestamp() as f64
    }

    #[test]
    fn test_partial_claude_does_not_imply_zero_usage() {
        let mut values = HashMap::new();
        values.insert(
            Provider::Claude,
            QuotaValue::Rows(vec![("7d".into(), Some(7.0), None)]),
        );
        let line = quota_line(&values, 150);
        assert!(line.contains("5h:n/a"), "got: {line}");
        assert!(line.contains("7d:7%"), "got: {line}");
    }

    #[test]
    fn test_reset_dates_shrink_with_terminal() {
        let now = local_ts(2026, 12, 15, 22, 0);
        let week = local_ts(2026, 12, 21, 15, 0);
        let five = local_ts(2026, 12, 16, 1, 30);
        let mut values = HashMap::new();
        values.insert(
            Provider::Claude,
            QuotaValue::Rows(vec![
                ("5h".into(), Some(10.0), Some(five)),
                ("7d".into(), Some(36.0), Some(week)),
                ("Fable".into(), Some(9.0), Some(week)),
            ]),
        );
        values.insert(
            Provider::Codex,
            QuotaValue::Rows(vec![("7d".into(), Some(82.0), None)]),
        );
        values.insert(
            Provider::Gemini,
            QuotaValue::Message("No quota data".into()),
        );
        values.insert(
            Provider::OpenCodeGo,
            QuotaValue::Rows(vec![
                ("5h".into(), Some(12.0), Some(five)),
                ("7d".into(), Some(34.0), Some(week)),
                ("30d".into(), Some(15.0), Some(week)),
            ]),
        );

        let wide = quota_line_at(&values, 260, now);
        assert!(
            wide.contains("5h:10%/3h30m(01:30) 7d:36%/5d17h(21Dec 15:00)"),
            "wide: {wide}"
        );
        assert!(
            wide.contains("OpenCode Go 5h:12%/3h30m(01:30)"),
            "wide: {wide}"
        );

        for width in [20, 60, 80, 120, 180] {
            let l = quota_line_at(&values, width, now);
            assert!(l.chars().count() <= width, "overflow at {width}: {l}");
        }
    }

    #[test]
    fn test_opencode_go_ultra_compact_uses_go_and_m() {
        let mut values = HashMap::new();
        values.insert(
            Provider::Claude,
            QuotaValue::Rows(vec![
                ("7d".into(), Some(48.0), None),
                ("Fable".into(), None, None),
            ]),
        );
        values.insert(
            Provider::Codex,
            QuotaValue::Rows(vec![("5h".into(), Some(5.0), None)]),
        );
        values.insert(
            Provider::Gemini,
            QuotaValue::Message("Verify: agy usage".into()),
        );
        values.insert(
            Provider::OpenCodeGo,
            QuotaValue::Rows(vec![
                ("5h".into(), Some(10.0), None),
                ("7d".into(), Some(20.0), None),
                ("30d".into(), Some(30.0), None),
            ]),
        );
        let compact = quota_line(&values, 62);
        assert!(compact.contains("Go 5:10% 7:20% M:30%"), "compact: {compact}");
        assert!(compact.contains("Ge verify"), "compact: {compact}");
    }

    #[test]
    fn test_colors() {
        assert_eq!(token_color("69%"), Color::Green);
        assert_eq!(token_color("70%"), Color::Yellow);
        assert_eq!(token_color("90%"), Color::Red);
        assert_eq!(token_color("0/24"), Color::Red);
        assert_eq!(token_color("9/35"), Color::Green);
        assert_eq!(token_color("TRUBA"), Color::Cyan);
        assert_eq!(token_color("OpenCode"), Color::Cyan);
        assert_eq!(token_color("Go"), Color::Cyan);
        assert_eq!(token_color("pending"), Color::Yellow);
        assert_eq!(token_color("working"), Color::Green);
        assert_eq!(token_color("|"), Color::Dim);
    }

    #[test]
    fn test_two_lines_and_truba() {
        let mut values = DashboardValues::default();
        values.providers.insert(
            Provider::Claude,
            QuotaValue::Rows(vec![("Fable".into(), Some(40.0), None)]),
        );
        values.providers.insert(
            Provider::Codex,
            QuotaValue::Rows(vec![("5h".into(), Some(10.0), None)]),
        );
        values.providers.insert(
            Provider::Gemini,
            QuotaValue::Rows(vec![("7d".into(), Some(20.0), None)]),
        );
        values.providers.insert(
            Provider::OpenCodeGo,
            QuotaValue::Rows(vec![("30d".into(), Some(15.0), None)]),
        );
        values.system = vec![
            ("CPU".into(), "8%".into()),
            ("Jobs".into(), "".into()),
        ];
        values.slurm = Some("0".into());

        assert!(quota_line(&values.providers, 120).contains("Fable:40%"));
        assert!(quota_line(&values.providers, 120).contains("OpenCode Go 30d:15%"));
        assert_eq!(status_line(&values, 100), "CPU 8% | Jobs 0");

        let mut truba = DashboardValues::default();
        let mut cuda = HashMap::new();
        cuda.insert("V100".into(), "1/1".into());
        cuda.insert("H100".into(), "0/1".into());
        cuda.insert("H200".into(), "1/2".into());
        truba.cuda = Some(cuda);
        truba.arf = Some(HashMap::new());
        let line = status_line(&truba, 80);
        assert!(line.starts_with("TRUBA H200:1/2 H100:0/1"), "got: {line}");
        assert!(line.contains("P100:?"), "got: {line}");
    }
}
