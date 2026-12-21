use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use chrono::DateTime;
use serde_json::Value;

use crate::cache::{cache_dir, load_cache, save_cache, CacheEntry, FileLock, RetainedState};
use crate::util::{home_dir, now_secs, run_command_timeout, which, CmdError};

pub const RATE_LIMIT_BACKOFF: f64 = 300.0;
pub const MAX_RATE_LIMIT_BACKOFF: f64 = 1800.0;
pub const RETENTION_SECONDS: f64 = 600.0;
pub const WEEKLY_RETENTION_SECONDS: f64 = f64::INFINITY;

const TRANSIENT_ERRORS: &[&str] = &["Request timed out", "Unable to fetch usage"];
const RATE_LIMIT_TERMS: &[&str] = &[
    "429",
    "rate limit",
    "rate_limit",
    "rate-limit",
    "too many",
    "cooldown",
];

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Provider {
    Claude,
    Codex,
    Gemini,
    OpenCodeGo,
}

impl Provider {
    pub const ALL: [Provider; 4] = [
        Provider::Claude,
        Provider::Codex,
        Provider::Gemini,
        Provider::OpenCodeGo,
    ];

    pub fn display_name(self) -> &'static str {
        match self {
            Provider::Claude => "Claude",
            Provider::Codex => "Codex",
            Provider::Gemini => "Gemini",
            Provider::OpenCodeGo => "OpenCode Go",
        }
    }

    pub fn short_name(self) -> &'static str {
        match self {
            Provider::Claude => "Cl",
            Provider::Codex => "Co",
            Provider::Gemini => "Ge",
            Provider::OpenCodeGo => "Go",
        }
    }

    pub fn cli_name(self) -> &'static str {
        match self {
            Provider::Claude => "claude",
            Provider::Codex => "codex",
            Provider::Gemini => "gemini",
            Provider::OpenCodeGo => "opencodego",
        }
    }

    pub fn cache_stem(self) -> &'static str {
        self.cli_name()
    }

    pub fn poll_interval_secs(self) -> f64 {
        match self {
            Provider::Claude => 240.0,
            Provider::Codex | Provider::Gemini | Provider::OpenCodeGo => 120.0,
        }
    }

    pub fn cache_ttl_secs(self) -> f64 {
        match self {
            Provider::Claude => 210.0,
            Provider::Codex | Provider::Gemini | Provider::OpenCodeGo => 105.0,
        }
    }
}

/// (label, used_percent, reset_unix_secs)
pub type WindowRow = (String, Option<f64>, Option<f64>);

#[derive(Debug, Clone, PartialEq)]
pub enum QuotaValue {
    Rows(Vec<WindowRow>),
    Message(String),
}

impl QuotaValue {
    pub fn as_rows(&self) -> Option<&[WindowRow]> {
        match self {
            QuotaValue::Rows(r) => Some(r),
            QuotaValue::Message(_) => None,
        }
    }
}

pub fn codexbar_bin() -> PathBuf {
    which("codexbar").unwrap_or_else(|| home_dir().join(".local/bin/codexbar"))
}

pub fn agy_bin() -> PathBuf {
    which("agy").unwrap_or_else(|| home_dir().join(".local/bin/agy"))
}

pub fn window_order(key: &str) -> usize {
    match key {
        "5h" => 0,
        "7d" | "24h" => 1,
        "30d" | "Fable" => 2,
        _ => 9,
    }
}

pub fn is_rate_limited(text: &str) -> bool {
    let lower = text.to_lowercase();
    RATE_LIMIT_TERMS.iter().any(|t| lower.contains(t))
}

pub fn base_label(label: &str) -> &str {
    let trimmed = label.trim_end_matches('*');
    trimmed.strip_prefix("OmO ").unwrap_or(trimmed)
}

pub fn is_omo_rows(rows: &[WindowRow]) -> bool {
    rows.first()
        .map(|r| r.0.starts_with("OmO "))
        .unwrap_or(false)
}

pub fn retention_for(key: &str, max_age: Option<f64>) -> f64 {
    if let Some(limit) = max_age {
        return limit;
    }
    if matches!(key, "7d" | "Fable" | "30d") {
        WEEKLY_RETENTION_SECONDS
    } else {
        RETENTION_SECONDS
    }
}

fn parse_iso_ts(s: &str) -> Option<f64> {
    let normalized = if let Some(prefix) = s.strip_suffix('Z') {
        format!("{prefix}+00:00")
    } else {
        s.to_string()
    };
    DateTime::parse_from_rfc3339(&normalized)
        .ok()
        .map(|dt| dt.timestamp() as f64 + f64::from(dt.timestamp_subsec_nanos()) / 1e9)
}

fn extract_error_text(err: &Value) -> String {
    if let Some(s) = err.as_str() {
        return s.to_string();
    }
    if let Some(msg) = err.get("message").and_then(|v| v.as_str()) {
        return msg.to_string();
    }
    err.to_string()
}

fn infer_window_label(
    provider: Provider,
    idx: usize,
    key: &str,
    mins: Option<i64>,
    labels: Option<&serde_json::Map<String, Value>>,
) -> Option<String> {
    if key == "Fable" {
        return Some("Fable".to_string());
    }

    let rate_label = labels
        .and_then(|m| m.get(key))
        .and_then(|v| v.as_str())
        .unwrap_or("")
        .to_lowercase();

    if idx == 2 {
        match provider {
            Provider::Claude => {
                if rate_label.contains("fable") {
                    return Some("Fable".to_string());
                }
                return None;
            }
            Provider::OpenCodeGo => {
                if let Some(m) = mins {
                    return Some(minutes_to_label(m, "30d"));
                }
                if rate_label.contains("month") || rate_label.contains("30d") {
                    return Some("30d".to_string());
                }
                return Some("30d".to_string());
            }
            _ => return None,
        }
    }

    if let Some(m) = mins {
        return Some(minutes_to_label(m, &(idx + 1).to_string()));
    }

    if rate_label.contains("month") || rate_label.contains("30d") {
        return Some("30d".to_string());
    }
    if rate_label.contains("week") || rate_label.contains("7d") {
        return Some("7d".to_string());
    }
    if rate_label.contains("5h") || rate_label.contains("session") {
        return Some("5h".to_string());
    }
    if rate_label.contains("24h") || rate_label.contains("day") {
        return Some("24h".to_string());
    }

    Some((idx + 1).to_string())
}

fn minutes_to_label(mins: i64, fallback: &str) -> String {
    match mins {
        300 => "5h".to_string(),
        1440 => "24h".to_string(),
        10080 => "7d".to_string(),
        40320..=44640 => "30d".to_string(),
        _ => fallback.to_string(),
    }
}

pub fn parse_codexbar(provider: Provider, data: &Value) -> QuotaValue {
    let row = match data.as_array() {
        Some(arr) => match arr.first() {
            Some(first) => first,
            None => return QuotaValue::Message("No quota data".to_string()),
        },
        None => data,
    };

    if let Some(err) = row.get("error").filter(|v| !v.is_null()) {
        let msg = extract_error_text(err).to_lowercase();
        if provider == Provider::OpenCodeGo && msg.contains("api key") {
            return QuotaValue::Message("Set OPENCODE_API_KEY".to_string());
        }
        if ["not logged", "unauthorized", "authenticate", "login required"]
            .iter()
            .any(|s| msg.contains(s))
        {
            return QuotaValue::Message(format!(
                "Sign in to {}",
                provider.display_name().to_lowercase()
            ));
        }
        return QuotaValue::Message("Unable to fetch usage".to_string());
    }

    let usage = row.get("usage").and_then(|v| v.as_object());
    let labels = row.get("rateWindowLabels").and_then(|v| v.as_object());

    let mut windows: Vec<(&str, &Value)> = Vec::new();
    for key in ["primary", "secondary", "tertiary"] {
        if let Some(item) = usage.and_then(|u| u.get(key)) {
            if item.is_object() {
                windows.push((key, item));
            } else {
                windows.push((key, &Value::Null));
            }
        } else {
            windows.push((key, &Value::Null));
        }
    }

    if provider == Provider::Claude {
        if let Some(extras) = usage
            .and_then(|u| u.get("extraRateWindows"))
            .and_then(|v| v.as_array())
        {
            for extra in extras {
                let id_str = extra.get("id").and_then(|v| v.as_str()).unwrap_or("");
                let title_str = extra.get("title").and_then(|v| v.as_str()).unwrap_or("");
                if format!("{id_str}{title_str}")
                    .to_lowercase()
                    .contains("fable")
                {
                    let win = extra.get("window").unwrap_or(extra);
                    windows.push(("Fable", win));
                }
            }
        }
    }

    let mut result: Vec<WindowRow> = Vec::new();
    for (i, (key, item)) in windows.into_iter().enumerate() {
        let Some(percent) = item.get("usedPercent").and_then(|v| v.as_f64()) else {
            continue;
        };
        let mins = item.get("windowMinutes").and_then(|v| v.as_i64());
        let Some(label) = infer_window_label(provider, i, key, mins, labels) else {
            continue;
        };
        let reset = item
            .get("resetsAt")
            .and_then(|v| v.as_str())
            .and_then(parse_iso_ts);
        result.push((label, Some(percent), reset));
    }

    if provider == Provider::Claude
        && !result.is_empty()
        && !result.iter().any(|r| r.0 == "Fable")
    {
        let has_breakdown = usage
            .and_then(|u| u.get("details"))
            .and_then(|v| v.as_array())
            .map(|sections| {
                sections.iter().any(|sec| {
                    sec.get("rows")
                        .and_then(|r| r.as_array())
                        .map(|rows| {
                            rows.iter().any(|entry| {
                                entry.get("id").and_then(|v| v.as_str())
                                    == Some("claude-model-breakdown")
                            })
                        })
                        .unwrap_or(false)
                })
            })
            .unwrap_or(false);
        if has_breakdown {
            result.push(("Fable".to_string(), None, None));
        }
    }

    if result.is_empty() {
        QuotaValue::Message("No quota data".to_string())
    } else {
        QuotaValue::Rows(result)
    }
}

pub fn parse_gemini(data: &Value) -> QuotaValue {
    let groups = data
        .get("command")
        .and_then(|c| c.get("data"))
        .unwrap_or(data)
        .get("groups")
        .and_then(|g| g.as_array());

    let mut usage = serde_json::Map::new();
    if let Some(groups) = groups {
        for group in groups {
            let name = group.get("name").and_then(|v| v.as_str()).unwrap_or("");
            if !name.to_lowercase().starts_with("gemini") {
                continue;
            }
            if let Some(buckets) = group.get("buckets").and_then(|v| v.as_array()) {
                for bucket in buckets {
                    let window = bucket.get("window").and_then(|v| v.as_str()).unwrap_or("");
                    let left = bucket.get("remaining_fraction").and_then(|v| v.as_f64());
                    let Some(left) = left else { continue };
                    if !(0.0..=1.0).contains(&left) {
                        continue;
                    }
                    let (key, mins) = match window {
                        "5h" => ("primary", 300),
                        "weekly" => ("secondary", 10080),
                        _ => continue,
                    };
                    let mut obj = serde_json::Map::new();
                    obj.insert("usedPercent".to_string(), Value::from(100.0 * (1.0 - left)));
                    obj.insert("windowMinutes".to_string(), Value::from(mins));
                    if let Some(rt) = bucket.get("reset_time") {
                        obj.insert("resetsAt".to_string(), rt.clone());
                    }
                    usage.insert(key.to_string(), Value::Object(obj));
                }
            }
        }
    }

    if usage.is_empty() {
        QuotaValue::Message("No quota data. Run agy usage".to_string())
    } else {
        let mut root = serde_json::Map::new();
        root.insert("usage".to_string(), Value::Object(usage));
        parse_codexbar(Provider::Gemini, &Value::Object(root))
    }
}

pub fn gemini_error(stderr: &[u8]) -> String {
    let message = String::from_utf8_lossy(stderr).to_lowercase();
    if message.contains("verify your account") {
        "Verify: agy usage".to_string()
    } else if message.contains("not logged in") || message.contains("sign in") {
        "Run agy login".to_string()
    } else {
        "Run agy usage".to_string()
    }
}

pub fn omo_claude(account: &Value, now: f64) -> Option<Vec<WindowRow>> {
    let updated_ms = account.get("updatedAt").and_then(|v| v.as_f64()).unwrap_or(0.0);
    let age = now - updated_ms / 1000.0;
    if !(0.0..600.0).contains(&age) {
        return None;
    }
    let mut usage = serde_json::Map::new();
    for window in account.get("windows").and_then(|v| v.as_array())? {
        let key = window.get("id").and_then(|v| v.as_str()).unwrap_or("");
        match key {
            "claude:7d_fable" => {
                let mut item = serde_json::Map::new();
                item.insert("id".to_string(), Value::from(key));
                item.insert("window".to_string(), window.clone());
                usage.insert(
                    "extraRateWindows".to_string(),
                    Value::Array(vec![Value::Object(item)]),
                );
            }
            "claude:5h" => {
                usage.insert("primary".to_string(), window.clone());
            }
            "claude:7d" => {
                usage.insert("secondary".to_string(), window.clone());
            }
            _ => {}
        }
    }
    let mut root = serde_json::Map::new();
    root.insert("usage".to_string(), Value::Object(usage));
    if let QuotaValue::Rows(rows) = parse_codexbar(Provider::Claude, &Value::Object(root)) {
        let filtered: Vec<WindowRow> = rows
            .into_iter()
            .filter(|r| r.2.map(|ts| ts > now).unwrap_or(true))
            .collect();
        if !filtered.is_empty() {
            return Some(filtered);
        }
    }
    None
}

pub fn omo_stale_fable(now: f64, path: Option<&Path>) -> Option<(f64, f64, f64)> {
    let default_path = home_dir().join(".omo/agent/subscription-usage.json");
    let path = path.unwrap_or(&default_path);
    let text = fs::read_to_string(path).ok()?;
    let root: Value = serde_json::from_str(&text).ok()?;
    let account = root
        .get("accounts")?
        .get("anthropic-subscription/default")?;
    for window in account.get("windows")?.as_array()? {
        if window.get("id").and_then(|v| v.as_str()) != Some("claude:7d_fable") {
            continue;
        }
        let pct = window.get("usedPercent")?.as_f64()?;
        let reset = parse_iso_ts(window.get("resetsAt")?.as_str()?)?;
        if reset > now {
            let seen_at = account
                .get("updatedAt")
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0)
                / 1000.0;
            return Some((pct, reset, seen_at));
        }
    }
    None
}

pub fn format_retained(
    windows: &HashMap<String, (f64, Option<f64>, f64)>,
    omo: bool,
    now: f64,
    max_age: Option<f64>,
) -> Option<Vec<WindowRow>> {
    let mut items: Vec<(&String, f64, f64)> = Vec::new();
    for (key, &(pct, reset, seen_at)) in windows {
        let limit = retention_for(key, max_age);
        if let Some(reset_ts) = reset {
            let age = now - seen_at;
            if reset_ts > now && age >= 0.0 && age < limit {
                items.push((key, pct, reset_ts));
            }
        }
    }
    items.sort_by(|a, b| (window_order(a.0), a.0.as_str()).cmp(&(window_order(b.0), b.0.as_str())));
    if items.is_empty() {
        return None;
    }
    let mut rows: Vec<WindowRow> = items
        .into_iter()
        .map(|(k, pct, reset)| (format!("{k}*"), Some(pct), Some(reset)))
        .collect();
    if omo {
        rows[0].0 = format!("OmO {}", rows[0].0);
    }
    Some(rows)
}

pub fn retain_windows(
    state: Option<&RetainedState>,
    current: QuotaValue,
    now: f64,
    max_age: Option<f64>,
) -> (QuotaValue, RetainedState) {
    let prev_omo = state.map(|s| s.omo).unwrap_or(false);
    let prev_windows = state.map(|s| s.windows.clone()).unwrap_or_default();

    match current {
        QuotaValue::Rows(rows) => {
            let cur_omo = is_omo_rows(&rows);
            let mut merged = if cur_omo == prev_omo {
                prev_windows
            } else {
                HashMap::new()
            };
            let mut display: HashMap<String, WindowRow> = HashMap::new();
            let mut missing: HashMap<String, WindowRow> = HashMap::new();

            for (label, pct, reset) in rows {
                let key = base_label(&label).to_string();
                let Some(pct_val) = pct else {
                    missing.insert(key.clone(), (key, None, None));
                    continue;
                };
                let stale = label.ends_with('*');
                let disp_label = if stale {
                    format!("{key}*")
                } else {
                    key.clone()
                };
                display.insert(key.clone(), (disp_label, Some(pct_val), reset));
                if !stale {
                    merged.insert(key, (pct_val, reset, now));
                }
            }

            let keys: Vec<String> = merged.keys().cloned().collect();
            for key in keys {
                if display.contains_key(&key) {
                    continue;
                }
                let (pct, reset, seen_at) = merged[&key];
                let limit = retention_for(&key, max_age);
                let age = now - seen_at;
                if reset.map(|r| r > now).unwrap_or(false) && age >= 0.0 && age < limit {
                    display.insert(key.clone(), (format!("{key}*"), Some(pct), reset));
                } else {
                    merged.remove(&key);
                }
            }

            for (key, row) in missing {
                display.entry(key).or_insert(row);
            }

            let mut ordered_keys: Vec<String> = display.keys().cloned().collect();
            ordered_keys.sort_by(|a, b| (window_order(a), a.as_str()).cmp(&(window_order(b), b.as_str())));
            let mut ordered: Vec<WindowRow> = ordered_keys
                .into_iter()
                .filter_map(|k| display.remove(&k))
                .collect();
            if cur_omo {
                if let Some(first) = ordered.first_mut() {
                    first.0 = format!("OmO {}", first.0);
                }
            }
            (
                QuotaValue::Rows(ordered),
                RetainedState {
                    omo: cur_omo,
                    windows: merged,
                },
            )
        }
        QuotaValue::Message(msg) => {
            if TRANSIENT_ERRORS.contains(&msg.as_str()) {
                if let Some(retained) = format_retained(&prev_windows, prev_omo, now, max_age) {
                    return (
                        QuotaValue::Rows(retained),
                        RetainedState {
                            omo: prev_omo,
                            windows: prev_windows,
                        },
                    );
                }
            }
            (QuotaValue::Message(msg), RetainedState::default())
        }
    }
}

pub fn valid_cached_rows(
    rows: &[WindowRow],
    state: &RetainedState,
    now: f64,
    max_age: Option<f64>,
) -> Vec<WindowRow> {
    let mut out = Vec::new();
    for (label, pct, reset) in rows {
        if pct.is_some() && label.ends_with('*') {
            let key = base_label(label);
            let seen_at = state.windows.get(key).map(|w| w.2).unwrap_or(0.0);
            let limit = retention_for(key, max_age);
            let age = now - seen_at;
            if !reset.map(|r| r > now).unwrap_or(false) || age < 0.0 || age >= limit {
                continue;
            }
        }
        out.push((label.clone(), *pct, *reset));
    }
    if state.omo {
        if let Some(first) = out.first_mut() {
            if !first.0.starts_with("OmO ") {
                first.0 = format!("OmO {}", first.0);
            }
        }
    }
    out
}

pub fn fill_fable_with_stale(
    value: QuotaValue,
    mut state: RetainedState,
    stale: Option<(f64, f64, f64)>,
) -> (QuotaValue, RetainedState) {
    let QuotaValue::Rows(mut rows) = value else {
        return (value, state);
    };
    if rows.is_empty() || state.omo {
        return (QuotaValue::Rows(rows), state);
    }
    if rows
        .iter()
        .any(|r| base_label(&r.0) == "Fable" && r.1.is_some())
    {
        return (QuotaValue::Rows(rows), state);
    }
    let Some((pct, reset, seen_at)) = stale else {
        return (QuotaValue::Rows(rows), state);
    };
    rows.retain(|r| base_label(&r.0) != "Fable");
    rows.push(("Fable*".to_string(), Some(pct), Some(reset)));
    state
        .windows
        .entry("Fable".to_string())
        .or_insert((pct, Some(reset), seen_at));
    (QuotaValue::Rows(rows), state)
}

pub fn run_codexbar(provider: Provider, extra: &[&str]) -> Result<(QuotaValue, bool), CmdError> {
    let cli = codexbar_bin();
    let mut args = vec!["usage", "--provider", provider.cli_name()];
    args.extend_from_slice(extra);
    args.extend_from_slice(&["--format", "json", "--json-only"]);

    let out = run_command_timeout(cli.as_os_str(), &args, &[], Duration::from_secs(35))?;
    let stderr = String::from_utf8_lossy(&out.stderr);
    let stdout_str = String::from_utf8_lossy(&out.stdout);
    let data: Option<Value> = if stdout_str.trim().is_empty() {
        None
    } else {
        serde_json::from_str(&stdout_str).ok()
    };

    if let Some(val) = data {
        let row = val
            .as_array()
            .and_then(|a| a.first())
            .unwrap_or(&val);
        if let Some(err) = row.get("error").filter(|v| !v.is_null()) {
            let err_text = extract_error_text(err);
            let limited = is_rate_limited(&err_text) || is_rate_limited(&stderr);
            return Ok((parse_codexbar(provider, &val), limited));
        }
        let parsed = parse_codexbar(provider, &val);
        let limited = match parsed {
            QuotaValue::Rows(_) => false,
            QuotaValue::Message(_) => is_rate_limited(&stderr),
        };
        return Ok((parsed, limited));
    }

    Ok((
        QuotaValue::Message("Unable to fetch usage".to_string()),
        is_rate_limited(&stderr),
    ))
}

pub fn fetch_cli_status(provider: Provider, allow_cli_fallback: bool) -> (QuotaValue, bool) {
    let res = match provider {
        Provider::Gemini => {
            let agy = agy_bin();
            match run_command_timeout(
                agy.as_os_str(),
                ["usage", "--json"],
                &[("AGY_CLI_DISABLE_AUTO_UPDATE", "true")],
                Duration::from_secs(60),
            ) {
                Ok(out) => {
                    let stdout_str = String::from_utf8_lossy(&out.stdout);
                    if !out.success || stdout_str.trim().is_empty() {
                        Ok((QuotaValue::Message(gemini_error(&out.stderr)), false))
                    } else {
                        match serde_json::from_str::<Value>(&stdout_str) {
                            Ok(v) => Ok((parse_gemini(&v), false)),
                            Err(_) => {
                                Ok((QuotaValue::Message("Unable to fetch usage".to_string()), false))
                            }
                        }
                    }
                }
                Err(e) => Err(e),
            }
        }
        Provider::Claude => match run_codexbar(Provider::Claude, &["--source", "oauth"]) {
            Ok((QuotaValue::Rows(rows), _)) => Ok((QuotaValue::Rows(rows), false)),
            Ok((result, true)) => {
                if allow_cli_fallback {
                    if let Ok((QuotaValue::Rows(rows), _)) =
                        run_codexbar(Provider::Claude, &["--source", "cli"])
                    {
                        return (QuotaValue::Rows(rows), true);
                    }
                }
                Ok((result, true))
            }
            Ok((_, false)) => run_codexbar(Provider::Claude, &[]),
            Err(e) => Err(e),
        },
        Provider::Codex | Provider::OpenCodeGo => run_codexbar(provider, &[]),
    };

    match res {
        Ok(pair) => pair,
        Err(CmdError::NotFound) => (
            QuotaValue::Message(
                if provider == Provider::Gemini {
                    "agy not found"
                } else {
                    "CodexBar not found"
                }
                .to_string(),
            ),
            false,
        ),
        Err(CmdError::Timeout) => (QuotaValue::Message("Request timed out".to_string()), false),
        Err(CmdError::Io(_)) => (
            QuotaValue::Message("Unable to fetch usage".to_string()),
            false,
        ),
    }
}

pub fn fetch_status_with_omo(
    provider: Provider,
    allow_cli_fallback: bool,
    omo_path: Option<&Path>,
    now: f64,
    cli_fetcher: impl FnOnce(Provider, bool) -> (QuotaValue, bool),
) -> (QuotaValue, bool) {
    let (live, limited) = cli_fetcher(provider, allow_cli_fallback);
    if provider != Provider::Claude {
        return (live, limited);
    }
    let labels: HashSet<&str> = match &live {
        QuotaValue::Rows(rows) => rows
            .iter()
            .filter(|r| r.1.is_some())
            .map(|r| r.0.as_str())
            .collect(),
        QuotaValue::Message(_) => HashSet::new(),
    };
    if labels.contains("5h") && labels.contains("Fable") {
        return (live, limited);
    }

    let default_path = home_dir().join(".omo/agent/subscription-usage.json");
    let path = omo_path.unwrap_or(&default_path);
    let cached = fs::read_to_string(path)
        .ok()
        .and_then(|s| serde_json::from_str::<Value>(&s).ok())
        .and_then(|v| {
            v.get("accounts")?
                .get("anthropic-subscription/default")
                .cloned()
        })
        .and_then(|acc| omo_claude(&acc, now));

    if let Some(mut cached_rows) = cached {
        let cached_labels: HashSet<&str> = cached_rows.iter().map(|r| r.0.as_str()).collect();
        if labels.len() < cached_labels.len() && labels.is_subset(&cached_labels) {
            cached_rows[0].0 = format!("OmO {}", cached_rows[0].0);
            return (QuotaValue::Rows(cached_rows), limited);
        }
    }
    (live, limited)
}

pub fn fetch_status(provider: Provider, allow_cli_fallback: bool) -> (QuotaValue, bool) {
    fetch_status_with_omo(
        provider,
        allow_cli_fallback,
        None,
        now_secs(),
        fetch_cli_status,
    )
}

pub fn fetch_shared_with<F, S>(
    provider: Provider,
    force: bool,
    cache_root: Option<&Path>,
    now_fn: impl Fn() -> f64,
    fetcher: F,
    stale_fable_fn: S,
) -> QuotaValue
where
    F: FnOnce(Provider, bool) -> (QuotaValue, bool),
    S: FnOnce(f64) -> Option<(f64, f64, f64)>,
{
    let owned_root;
    let root = match cache_root {
        Some(p) => p,
        None => match cache_dir() {
            Some(p) => {
                owned_root = p;
                &owned_root
            }
            None => return fetcher(provider, true).0,
        },
    };

    let stem = provider.cache_stem();
    let lock_path = root.join(format!("{stem}.lock"));
    let data_path = root.join(format!("{stem}.json"));
    let Some(_lock) = FileLock::acquire(&lock_path) else {
        return fetcher(provider, true).0;
    };

    let now = now_fn();
    let entry = load_cache(&data_path);
    let retained_now = format_retained(&entry.state.windows, entry.state.omo, now, None);

    if !force {
        if let Some(ref cached_rows) = entry.rows {
            let age = now - entry.ts;
            if age >= 0.0 && age < provider.cache_ttl_secs() {
                let rows = valid_cached_rows(cached_rows, &entry.state, now, None);
                if !rows.is_empty() {
                    return QuotaValue::Rows(rows);
                }
            }
        }
        if now < entry.backoff_until {
            if let Some(mut ret) = retained_now {
                if let Some(ref cached_rows) = entry.rows {
                    if cached_rows.iter().any(|r| r.0 == "Fable" && r.1.is_none())
                        && !ret.iter().any(|r| base_label(&r.0) == "Fable")
                    {
                        ret.push(("Fable".to_string(), None, None));
                    }
                }
                if provider == Provider::Claude {
                    let (filled, _) = fill_fable_with_stale(
                        QuotaValue::Rows(ret),
                        entry.state.clone(),
                        stale_fable_fn(now),
                    );
                    return filled;
                }
                return QuotaValue::Rows(ret);
            }
            return QuotaValue::Message("Unable to fetch usage".to_string());
        }
    }

    let (live, limited) = fetcher(provider, retained_now.is_none());
    let now = now_fn();
    let live_was_rows = live.as_rows().is_some();
    let (mut merged, mut next_state) = retain_windows(Some(&entry.state), live, now, None);
    if provider == Provider::Claude {
        let pair = fill_fable_with_stale(merged, next_state, stale_fable_fn(now));
        merged = pair.0;
        next_state = pair.1;
    }

    let failures = if limited { entry.failures + 1 } else { 0 };
    let delay = (RATE_LIMIT_BACKOFF * 2f64.powi(failures.saturating_sub(1) as i32))
        .min(MAX_RATE_LIMIT_BACKOFF);
    let payload = CacheEntry {
        ts: if live_was_rows { now } else { entry.ts },
        rows: merged.as_rows().map(|r| r.to_vec()),
        state: next_state,
        backoff_until: if limited { now + delay } else { 0.0 },
        failures,
    };
    save_cache(&data_path, &payload);
    merged
}

pub fn fetch_shared(provider: Provider, force: bool) -> QuotaValue {
    fetch_shared_with(
        provider,
        force,
        None,
        now_secs,
        fetch_status,
        |now| omo_stale_fable(now, None),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::cell::Cell;

    #[test]
    fn test_opencode_go_parsing_windows_and_errors() {
        let payload = json!([{
            "provider": "opencodego",
            "usage": {
                "primary": {"usedPercent": 18, "windowMinutes": 300, "resetsAt": "1970-01-01T01:00:00Z"},
                "secondary": {"usedPercent": 42, "windowMinutes": 10080, "resetsAt": "1970-01-08T00:00:00Z"},
                "tertiary": {"usedPercent": 15, "windowMinutes": 43200, "resetsAt": "1970-02-01T00:00:00Z"}
            }
        }]);
        assert_eq!(
            parse_codexbar(Provider::OpenCodeGo, &payload),
            QuotaValue::Rows(vec![
                ("5h".into(), Some(18.0), Some(3600.0)),
                ("7d".into(), Some(42.0), Some(604800.0)),
                ("30d".into(), Some(15.0), Some(2678400.0)),
            ])
        );

        let err_obj = json!([{
            "provider": "opencodego",
            "error": {
                "code": 1,
                "message": "No OpenCode Go API key configured. Set OPENCODE_API_KEY or add apiKey to the CodexBar config.",
                "kind": "provider"
            }
        }]);
        assert_eq!(
            parse_codexbar(Provider::OpenCodeGo, &err_obj),
            QuotaValue::Message("Set OPENCODE_API_KEY".to_string())
        );
    }

    #[test]
    fn test_omo_fallback_expires_and_preserves_fable() {
        let account = json!({
            "updatedAt": 100000,
            "windows": [
                {"id": "claude:7d", "windowMinutes": 10080, "usedPercent": 7},
                {"id": "claude:7d_fable", "windowMinutes": 10080, "usedPercent": 9}
            ]
        });
        assert_eq!(
            omo_claude(&account, 101.0),
            Some(vec![
                ("7d".into(), Some(7.0), None),
                ("Fable".into(), Some(9.0), None)
            ])
        );
        assert_eq!(omo_claude(&account, 701.0), None);
    }

    #[test]
    fn test_fable_without_session_and_tertiary() {
        let usage = json!([{
            "usage": {
                "secondary": {"usedPercent": 40, "windowMinutes": 10080},
                "extraRateWindows": [{"id": "claude-weekly-scoped-fable", "window": {"usedPercent": 50}}]
            }
        }]);
        assert_eq!(
            parse_codexbar(Provider::Claude, &usage),
            QuotaValue::Rows(vec![
                ("7d".into(), Some(40.0), None),
                ("Fable".into(), Some(50.0), None)
            ])
        );

        let tertiary_fable = json!([{
            "rateWindowLabels": {"tertiary": "Fable only"},
            "usage": {
                "secondary": {"usedPercent": 49, "windowMinutes": 10080},
                "tertiary": {"usedPercent": 85, "windowMinutes": 10080}
            }
        }]);
        assert_eq!(
            parse_codexbar(Provider::Claude, &tertiary_fable),
            QuotaValue::Rows(vec![
                ("7d".into(), Some(49.0), None),
                ("Fable".into(), Some(85.0), None)
            ])
        );
    }

    #[test]
    fn test_codex_reset_and_gemini_remaining() {
        let codex = json!({"usage": {"primary": {"usedPercent": 0, "windowMinutes": 300, "resetsAt": "1970-01-01T01:00:00Z"}}});
        assert_eq!(
            parse_codexbar(Provider::Codex, &codex),
            QuotaValue::Rows(vec![("5h".into(), Some(0.0), Some(3600.0))])
        );

        let gemini = json!({
            "command": {"data": {"groups": [
                {"name": "Gemini Models", "buckets": [
                    {"window": "weekly", "remaining_fraction": 0.75},
                    {"window": "5h", "remaining_fraction": 1}
                ]},
                {"name": "Claude and GPT models", "buckets": [
                    {"window": "weekly", "remaining_fraction": 0}
                ]}
            ]}}
        });
        assert_eq!(
            parse_gemini(&gemini),
            QuotaValue::Rows(vec![
                ("5h".into(), Some(0.0), None),
                ("7d".into(), Some(25.0), None)
            ])
        );
    }

    #[test]
    fn test_retain_windows_lifecycle() {
        let reset = 6000.0;
        let (rows, state) = retain_windows(
            None,
            QuotaValue::Rows(vec![
                ("5h".into(), Some(12.0), Some(reset)),
                ("7d".into(), Some(49.0), Some(reset)),
                ("Fable".into(), Some(85.0), Some(reset)),
            ]),
            1000.0,
            None,
        );
        assert_eq!(
            rows,
            QuotaValue::Rows(vec![
                ("5h".into(), Some(12.0), Some(reset)),
                ("7d".into(), Some(49.0), Some(reset)),
                ("Fable".into(), Some(85.0), Some(reset)),
            ])
        );

        let (rows, state) = retain_windows(
            Some(&state),
            QuotaValue::Rows(vec![
                ("7d".into(), Some(48.0), Some(reset)),
                ("Fable".into(), None, None),
            ]),
            1180.0,
            None,
        );
        assert_eq!(
            rows,
            QuotaValue::Rows(vec![
                ("5h*".into(), Some(12.0), Some(reset)),
                ("7d".into(), Some(48.0), Some(reset)),
                ("Fable*".into(), Some(85.0), Some(reset)),
            ])
        );

        let (err_rows, state) = retain_windows(
            Some(&state),
            QuotaValue::Message("Unable to fetch usage".into()),
            1300.0,
            None,
        );
        assert_eq!(
            err_rows,
            QuotaValue::Rows(vec![
                ("5h*".into(), Some(12.0), Some(reset)),
                ("7d*".into(), Some(48.0), Some(reset)),
                ("Fable*".into(), Some(85.0), Some(reset)),
            ])
        );

        // 5h expires after 600s, weekly Fable* stays until reset
        let (rows, state) = retain_windows(
            Some(&state),
            QuotaValue::Rows(vec![
                ("7d".into(), Some(48.0), Some(reset)),
                ("Fable".into(), None, None),
            ]),
            1601.0,
            None,
        );
        assert_eq!(
            rows,
            QuotaValue::Rows(vec![
                ("7d".into(), Some(48.0), Some(reset)),
                ("Fable*".into(), Some(85.0), Some(reset)),
            ])
        );

        // After reset time, falls back to Fable:n/a
        let (rows, _) = retain_windows(
            Some(&state),
            QuotaValue::Rows(vec![
                ("7d".into(), Some(48.0), Some(9000.0)),
                ("Fable".into(), None, None),
            ]),
            6001.0,
            None,
        );
        assert_eq!(
            rows,
            QuotaValue::Rows(vec![
                ("7d".into(), Some(48.0), Some(9000.0)),
                ("Fable".into(), None, None),
            ])
        );

        // Auth errors surface immediately
        let (auth, _) = retain_windows(
            Some(&state),
            QuotaValue::Message("Sign in to claude".into()),
            4610.0,
            None,
        );
        assert_eq!(auth, QuotaValue::Message("Sign in to claude".into()));
    }

    #[test]
    fn test_shared_cache_dedup_and_backoff() {
        let dir = std::env::temp_dir().join(format!("herdr-quota-test-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();

        let reset = 5000.0;
        let fresh = QuotaValue::Rows(vec![
            ("7d".into(), Some(49.0), Some(reset)),
            ("Fable".into(), Some(85.0), Some(reset)),
        ]);
        let calls = Cell::new(0);

        let r1 = fetch_shared_with(
            Provider::Claude,
            false,
            Some(&dir),
            || 1000.0,
            |_, _| {
                calls.set(calls.get() + 1);
                (fresh.clone(), false)
            },
            |_| None,
        );
        assert_eq!(r1, fresh);
        assert_eq!(calls.get(), 1);

        // Within TTL: uses cache
        let r2 = fetch_shared_with(
            Provider::Claude,
            false,
            Some(&dir),
            || 1050.0,
            |_, _| {
                calls.set(calls.get() + 1);
                (fresh.clone(), false)
            },
            |_| None,
        );
        assert_eq!(r2, fresh);
        assert_eq!(calls.get(), 1);

        // After TTL, rate limited -> retains unexpired windows and sets backoff
        let r3 = fetch_shared_with(
            Provider::Claude,
            false,
            Some(&dir),
            || 1250.0,
            |_, _| {
                calls.set(calls.get() + 1);
                (QuotaValue::Message("Unable to fetch usage".into()), true)
            },
            |_| None,
        );
        assert_eq!(
            r3,
            QuotaValue::Rows(vec![
                ("7d*".into(), Some(49.0), Some(reset)),
                ("Fable*".into(), Some(85.0), Some(reset)),
            ])
        );
        assert_eq!(calls.get(), 2);

        // During backoff: serves retained without calling fetcher
        let r4 = fetch_shared_with(
            Provider::Claude,
            false,
            Some(&dir),
            || 1400.0,
            |_, _| {
                calls.set(calls.get() + 1);
                (fresh.clone(), false)
            },
            |_| None,
        );
        assert_eq!(r4, r3);
        assert_eq!(calls.get(), 2);

        // Force refresh bypasses backoff
        let r5 = fetch_shared_with(
            Provider::Claude,
            true,
            Some(&dir),
            || 1410.0,
            |_, _| {
                calls.set(calls.get() + 1);
                (fresh.clone(), false)
            },
            |_| None,
        );
        assert_eq!(r5, fresh);
        assert_eq!(calls.get(), 3);

        let _ = fs::remove_dir_all(&dir);
    }
}
