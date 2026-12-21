use std::collections::{BTreeMap, HashMap};
use std::env;
use std::ffi::{CString, OsStr};
use std::fs;
use std::os::unix::ffi::OsStrExt;
use std::path::Path;
use std::thread;
use std::time::Duration;

use serde_json::Value;

use crate::util::{home_dir, run_command_timeout, which};

pub fn run(program: &str, args: &[&str], timeout_secs: u64) -> Option<String> {
    let out = run_command_timeout(
        OsStr::new(program),
        args,
        &[],
        Duration::from_secs(timeout_secs),
    )
    .ok()?;
    if !out.success {
        return None;
    }
    Some(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

pub fn listing(kind: &str, options: &[&str]) -> Option<Vec<Value>> {
    if env::var("HERDR_ENV").ok().as_deref() != Some("1") {
        return None;
    }
    let bin = env::var("HERDR_BIN_PATH")
        .ok()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "herdr".to_string());
    let mut args: Vec<&str> = vec![kind, "list"];
    args.extend_from_slice(options);
    let raw = run(&bin, &args, 2)?;
    let parsed: Value = serde_json::from_str(&raw).ok()?;
    let key = format!("{kind}s");
    parsed
        .get("result")
        .and_then(|r| r.get(&key))
        .and_then(|v| v.as_array())
        .cloned()
}

#[cfg(target_os = "linux")]
fn cpu_ticks() -> Option<(u64, u64)> {
    let text = fs::read_to_string("/proc/stat").ok()?;
    let line = text.lines().next()?;
    let ticks: Vec<u64> = line
        .split_whitespace()
        .skip(1)
        .take(8)
        .filter_map(|s| s.parse::<u64>().ok())
        .collect();
    if ticks.len() < 5 {
        return None;
    }
    let total: u64 = ticks.iter().sum();
    let idle = ticks[3].saturating_add(ticks[4]);
    Some((total, idle))
}

#[cfg(target_os = "linux")]
fn mem_usage() -> Option<(u64, u64)> {
    let text = fs::read_to_string("/proc/meminfo").ok()?;
    let mut total = None;
    let mut available = None;
    for line in text.lines() {
        if let Some((k, v)) = line.split_once(':') {
            let val = v.split_whitespace().next().and_then(|n| n.parse::<u64>().ok());
            match k.trim() {
                "MemTotal" => total = val,
                "MemAvailable" => available = val,
                _ => {}
            }
        }
    }
    let total = total?;
    let available = available?;
    Some((total.saturating_sub(available), total))
}

fn disk_usage(path: &Path) -> Option<(u64, u64)> {
    let c_path = CString::new(path.as_os_str().as_bytes()).ok()?;
    let mut st: libc::statvfs = unsafe { std::mem::zeroed() };
    let rc = unsafe { libc::statvfs(c_path.as_ptr(), &mut st) };
    if rc != 0 {
        return None;
    }
    let frsize = st.f_frsize as u64;
    let total = (st.f_blocks as u64).saturating_mul(frsize);
    let free = (st.f_bfree as u64).saturating_mul(frsize);
    let used = total.saturating_sub(free);
    Some((used, total))
}

fn load_avg_1m() -> Option<f64> {
    let mut avg = [0.0f64; 3];
    let rc = unsafe { libc::getloadavg(avg.as_mut_ptr(), 3) };
    if rc >= 1 {
        Some(avg[0])
    } else {
        None
    }
}

pub fn meter_pct(used: u64, total: u64) -> String {
    let ratio = (used as f64) / (total.max(1) as f64);
    format!("{:.0}%", ratio * 100.0)
}

pub fn parse_jobs_output(raw: Option<&str>) -> String {
    let Some(raw) = raw else {
        return "n/a".to_string();
    };
    let mut counts: Vec<(String, usize)> = Vec::new();
    let mut index: HashMap<String, usize> = HashMap::new();
    for state in raw.split_whitespace() {
        let label = match state {
            "RUNNING" => "running",
            "PENDING" => "pending",
            "COMPLETING" => "finishing",
            other => other,
        };
        if let Some(&idx) = index.get(label) {
            counts[idx].1 += 1;
        } else {
            index.insert(label.to_string(), counts.len());
            counts.push((label.to_string(), 1));
        }
    }
    if counts.is_empty() {
        "0".to_string()
    } else {
        counts
            .into_iter()
            .map(|(k, n)| format!("{n} {k}"))
            .collect::<Vec<_>>()
            .join("   ")
    }
}

pub fn jobs() -> String {
    if which("squeue").is_none() {
        return "—".to_string();
    }
    let raw = run("squeue", &["--me", "-h", "-o", "%T"], 2);
    parse_jobs_output(raw.as_deref())
}

pub fn summarize_agents(agents: Option<&[Value]>) -> String {
    let Some(agents) = agents else {
        return "—".to_string();
    };
    let mut counts: HashMap<&str, usize> = HashMap::new();
    for a in agents {
        if let Some(st) = a.get("agent_status").and_then(|v| v.as_str()) {
            *counts.entry(st).or_insert(0) += 1;
        }
    }
    let order = ["blocked", "working", "done", "idle", "unknown"];
    let parts: Vec<String> = order
        .iter()
        .filter_map(|&k| counts.get(k).map(|&n| format!("{n} {k}")))
        .collect();
    if parts.is_empty() {
        "0".to_string()
    } else {
        parts.join(", ")
    }
}

pub fn snapshot() -> Vec<(String, String)> {
    #[cfg(target_os = "linux")]
    let start_cpu = cpu_ticks();

    let agents = listing("agent", &[]);

    let mut rows: Vec<(String, String)> = Vec::new();

    #[cfg(target_os = "linux")]
    {
        thread::sleep(Duration::from_millis(200));
        if let (Some((start, idle)), Some((end, rest))) = (start_cpu, cpu_ticks()) {
            let total_delta = end.saturating_sub(start);
            let busy_delta = total_delta.saturating_sub(rest.saturating_sub(idle));
            rows.push(("CPU".to_string(), meter_pct(busy_delta, total_delta)));
        }
        if let Some((used, total)) = mem_usage() {
            rows.push(("RAM".to_string(), meter_pct(used, total)));
        }
    }

    if let Some((used, total)) = disk_usage(&home_dir()) {
        rows.push(("Disk".to_string(), meter_pct(used, total)));
    }

    rows.push((String::new(), summarize_agents(agents.as_deref())));
    rows.push(("Jobs".to_string(), "…".to_string()));
    if let Some(load) = load_avg_1m() {
        rows.push(("Load".to_string(), format!("{load:.1}")));
    }
    rows
}

fn hostname_short() -> String {
    let mut buf = [0u8; 256];
    let rc = unsafe { libc::gethostname(buf.as_mut_ptr() as *mut libc::c_char, buf.len()) };
    if rc != 0 {
        return String::new();
    }
    let end = buf.iter().position(|&b| b == 0).unwrap_or(buf.len());
    let full = String::from_utf8_lossy(&buf[..end]);
    full.split('.').next().unwrap_or("").to_string()
}

pub fn truba_host() -> bool {
    let host = hostname_short();
    host == "cuda-ui" || host.starts_with("arf-ui")
}

pub fn idle_nodes(raw: Option<&str>) -> HashMap<String, String> {
    let mut nodes: HashMap<&str, BTreeMap<String, bool>> = HashMap::new();
    for line in raw.unwrap_or("").lines() {
        let fields: Vec<&str> = line.split('|').collect();
        if fields.len() != 4 {
            continue;
        }
        let (node, state, gres, features) = (fields[0], fields[1], fields[2], fields[3]);
        if !gres.contains("gpu:") {
            continue;
        }
        let f_upper = features.to_uppercase();
        let g_upper = gres.to_uppercase();
        let tags: Vec<&str> = f_upper.split(',').chain(g_upper.split(':')).collect();
        let mut model = ["H200", "H100", "A100", "V100", "P100"]
            .into_iter()
            .find(|m| tags.contains(m));
        if model.is_none() {
            model = [("akya", "V100"), ("barbun", "P100"), ("palamut", "A100")]
                .into_iter()
                .find(|(prefix, _)| node.starts_with(prefix))
                .map(|(_, m)| m);
        }
        if let Some(m) = model {
            nodes
                .entry(m)
                .or_default()
                .insert(node.to_string(), state.eq_ignore_ascii_case("idle"));
        }
    }
    nodes
        .into_iter()
        .map(|(m, states)| {
            let idle = states.values().filter(|&&v| v).count();
            (m.to_string(), format!("{idle}/{}", states.len()))
        })
        .collect()
}

pub fn cluster_nodes(cluster: &str) -> HashMap<String, String> {
    let local = if hostname_short().starts_with("cuda-ui") {
        "cuda"
    } else {
        "arf"
    };
    let raw = if cluster != local {
        let host = if cluster == "cuda" { "cuda-ui" } else { "arf-ui3" };
        run(
            "ssh",
            &[
                "-n",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "ConnectTimeout=8",
                host,
                "sinfo -N -h -o '%N|%T|%G|%f'",
            ],
            18,
        )
    } else {
        run("sinfo", &["-N", "-h", "-o", "%N|%T|%G|%f"], 18)
    };
    idle_nodes(raw.as_deref())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn test_queue_parsing() {
        assert_eq!(parse_jobs_output(None), "n/a");
        assert_eq!(parse_jobs_output(Some("")), "0");
        assert_eq!(
            parse_jobs_output(Some("RUNNING\nRUNNING\nPENDING")),
            "2 running   1 pending"
        );
    }

    #[test]
    fn test_compact_agent_summary() {
        let agents = vec![json!({"agent_status": "idle"})];
        assert_eq!(summarize_agents(Some(&agents)), "1 idle");
        assert_eq!(summarize_agents(None), "—");
    }

    #[test]
    fn test_truba_idle_nodes() {
        let raw = "akya1|idle|gpu:4|akya-cuda\nakya1|idle|gpu:4|akya-cuda\n\
                   k1|mixed|gpu:4|H100\nk2|idle*|gpu:4|H200\nk3|idle|gpu:4|H200";
        let counts = idle_nodes(Some(raw));
        assert_eq!(counts.get("V100").map(String::as_str), Some("1/1"));
        assert_eq!(counts.get("H100").map(String::as_str), Some("0/1"));
        assert_eq!(counts.get("H200").map(String::as_str), Some("1/2"));
    }
}
