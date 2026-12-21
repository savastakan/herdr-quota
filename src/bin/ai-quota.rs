use std::env;
use std::fs::{self, File};
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};
use std::process::{self, Command};
use std::thread;
use std::time::{Duration, Instant};

use serde_json::Value;

fn herdr(args: &[&str]) -> Result<Value, String> {
    let bin = env::var("HERDR_BIN_PATH")
        .ok()
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "herdr".to_string());
    let out = Command::new(&bin)
        .args(args)
        .output()
        .map_err(|e| format!("failed to run {bin}: {e}"))?;
    if !out.status.success() {
        return Err(format!(
            "herdr {:?} failed: {}",
            args,
            String::from_utf8_lossy(&out.stderr)
        ));
    }
    let parsed: Value =
        serde_json::from_slice(&out.stdout).map_err(|e| format!("invalid JSON: {e}"))?;
    parsed
        .get("result")
        .cloned()
        .ok_or_else(|| "missing result in herdr output".to_string())
}

fn runs_dashboard(pane_id: &str) -> bool {
    let Ok(res) = herdr(&["pane", "process-info", "--pane", pane_id]) else {
        return true;
    };
    let Some(procs) = res
        .get("process_info")
        .and_then(|pi| pi.get("foreground_processes"))
        .and_then(|v| v.as_array())
    else {
        return false;
    };
    procs.iter().any(|proc| {
        let cmdline = proc
            .get("cmdline")
            .and_then(|v| v.as_str())
            .map(String::from)
            .unwrap_or_else(|| {
                proc.get("argv")
                    .and_then(|v| v.as_array())
                    .map(|arr| {
                        arr.iter()
                            .filter_map(|x| x.as_str())
                            .collect::<Vec<_>>()
                            .join(" ")
                    })
                    .unwrap_or_default()
            });
        cmdline.contains("herdr-quota") || cmdline.contains("quota.py")
    })
}

fn plugin_root() -> PathBuf {
    let exe = env::current_exe()
        .ok()
        .and_then(|p| fs::canonicalize(p).ok())
        .unwrap_or_else(|| PathBuf::from("."));
    // Binary normally lives at <plugin_root>/target/release/ai-quota
    if let Some(dir) = exe.parent() {
        if dir.join("herdr-plugin.toml").exists() {
            return dir.to_path_buf();
        }
        if let Some(target_dir) = dir.parent() {
            if let Some(root) = target_dir.parent() {
                if root.join("herdr-plugin.toml").exists() {
                    return root.to_path_buf();
                }
            }
        }
        return dir.to_path_buf();
    }
    PathBuf::from("/")
}

fn main() {
    if env::var("HERDR_ENV").ok().as_deref() != Some("1") {
        eprintln!("Run inside Herdr.");
        process::exit(1);
    }

    let args: Vec<String> = env::args().skip(1).collect();
    if !(args.is_empty() || (args.len() == 1 && args[0] == "--panel")) {
        eprintln!("Usage: ai-quota [--panel]");
        process::exit(1);
    }

    let is_startup = env::var("HERDR_PLUGIN_EVENT").ok().as_deref() == Some("startup");
    let target = env::var("HERDR_PANE_ID").unwrap_or_default();
    if is_startup && target.is_empty() {
        return;
    }
    if target.is_empty() {
        eprintln!("HERDR_PANE_ID is not set.");
        process::exit(1);
    }
    let workspace_id = env::var("HERDR_WORKSPACE_ID").unwrap_or_default();
    let tab_id = env::var("HERDR_TAB_ID").unwrap_or_default();

    let here = plugin_root();
    let lock_target = if here.join("herdr-plugin.toml").exists() {
        here.join("herdr-plugin.toml")
    } else {
        env::current_exe().unwrap_or_else(|_| here.clone())
    };
    let _lock = File::open(&lock_target).ok().inspect(|f| unsafe {
        libc::flock(f.as_raw_fd(), libc::LOCK_EX);
    });

    if let Ok(list_res) = herdr(&["pane", "list", "--workspace", &workspace_id]) {
        if let Some(panes) = list_res.get("panes").and_then(|v| v.as_array()) {
            for p in panes {
                let label = p.get("label").and_then(|v| v.as_str()).unwrap_or("");
                let p_tab = p.get("tab_id").and_then(|v| v.as_str()).unwrap_or("");
                let p_cwd = p.get("cwd").and_then(|v| v.as_str()).unwrap_or("/");
                let p_id = p.get("pane_id").and_then(|v| v.as_str()).unwrap_or("");
                let canon_cwd = fs::canonicalize(Path::new(p_cwd))
                    .unwrap_or_else(|_| PathBuf::from(p_cwd));
                if label == "AI Quota" && p_tab == tab_id && canon_cwd == here {
                    if runs_dashboard(p_id) {
                        return;
                    }
                    if p_id != target {
                        let _ = herdr(&["pane", "close", p_id]);
                    }
                }
            }
        }
    }

    let opened = match herdr(&[
        "plugin",
        "pane",
        "open",
        "--plugin",
        "stakan.quota",
        "--entrypoint",
        "dashboard",
        "--placement",
        "split",
        "--direction",
        "down",
        "--target-pane",
        &target,
        "--no-focus",
    ]) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("{e}");
            process::exit(1);
        }
    };

    let Some(pane) = opened
        .get("plugin_pane")
        .and_then(|v| v.get("pane"))
        .and_then(|v| v.get("pane_id"))
        .and_then(|v| v.as_str())
    else {
        return;
    };

    let _ = herdr(&[
        "pane",
        "resize",
        "--pane",
        pane,
        "--direction",
        "down",
        "--amount",
        "0.40",
    ]);

    let deadline = Instant::now() + Duration::from_secs(3);
    while !runs_dashboard(pane) && Instant::now() < deadline {
        thread::sleep(Duration::from_millis(50));
    }
}
