use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{json, Value};

const FAKE_HERDR: &str = r#"#!/usr/bin/env python3
import json, os, sys
with open(os.environ['FAKE_HERDR_LOG'], 'a') as log:
    log.write(json.dumps(sys.argv[1:]) + '\n')
if sys.argv[1:3] == ['pane', 'list']:
    result = {'panes': json.loads(os.environ['FAKE_HERDR_PANES'])}
elif sys.argv[1:4] == ['plugin', 'pane', 'open']:
    result = {'plugin_pane': {'pane': {'pane_id': 'w1:p2'}}}
elif sys.argv[1:3] == ['pane', 'process-info']:
    result = {'process_info': {'foreground_processes': [{'cmdline': 'target/release/herdr-quota'}]}}
else:
    result = {}
print(json.dumps({'result': result}))
"#;

fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn launch(panes: Value, env_pairs: &[(&str, &str)]) -> (std::process::Output, Vec<Vec<String>>) {
    let tmp = std::env::temp_dir().join(format!(
        "herdr-quota-startup-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    fs::create_dir_all(&tmp).unwrap();
    let fake = tmp.join("herdr");
    fs::write(&fake, FAKE_HERDR).unwrap();
    fs::set_permissions(&fake, fs::Permissions::from_mode(0o755)).unwrap();
    let log = tmp.join("calls");
    fs::write(&log, "").unwrap();

    let bin = env!("CARGO_BIN_EXE_ai-quota");
    let mut cmd = Command::new(bin);
    for (k, _) in std::env::vars() {
        if k.starts_with("HERDR_") {
            cmd.env_remove(k);
        }
    }
    cmd.env("HERDR_ENV", "1")
        .env("HERDR_BIN_PATH", &fake)
        .env("HERDR_PLUGIN_EVENT", "startup")
        .env("FAKE_HERDR_LOG", &log)
        .env("FAKE_HERDR_PANES", panes.to_string());
    for (k, v) in env_pairs {
        cmd.env(k, v);
    }
    let output = cmd.output().unwrap();
    let log_text = fs::read_to_string(&log).unwrap_or_default();
    let calls: Vec<Vec<String>> = log_text
        .lines()
        .filter(|l| !l.trim().is_empty())
        .map(|l| serde_json::from_str(l).unwrap())
        .collect();
    let _ = fs::remove_dir_all(&tmp);
    (output, calls)
}

#[test]
fn test_manifest_runs_rust_launcher_at_startup() {
    let manifest = fs::read_to_string(repo_root().join("herdr-plugin.toml")).unwrap();
    assert!(manifest.contains("[[build]]\ncommand = [\"cargo\", \"build\", \"--release\", \"--locked\"]"));
    assert!(manifest.contains("[[startup]]\ncommand = [\"target/release/ai-quota\"]"));
    assert!(manifest.contains("command = [\"target/release/herdr-quota\"]"));
}

#[test]
fn test_opens_panel_in_active_workspace() {
    let (done, calls) = launch(
        json!([]),
        &[
            ("HERDR_WORKSPACE_ID", "w1"),
            ("HERDR_TAB_ID", "w1:t1"),
            ("HERDR_PANE_ID", "w1:p1"),
        ],
    );
    assert!(
        done.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&done.stderr)
    );
    let opened: Vec<&Vec<String>> = calls
        .iter()
        .filter(|c| c.len() >= 3 && c[0] == "plugin" && c[1] == "pane" && c[2] == "open")
        .collect();
    assert_eq!(opened.len(), 1);
    assert!(opened[0].contains(&"--no-focus".to_string()));
    let idx = opened[0].iter().position(|s| s == "--target-pane").unwrap();
    assert_eq!(opened[0][idx + 1], "w1:p1");
}

#[test]
fn test_keeps_restored_panel() {
    let root = fs::canonicalize(Path::new(env!("CARGO_MANIFEST_DIR"))).unwrap();
    let panel = json!([{
        "pane_id": "w1:p2",
        "label": "AI Quota",
        "tab_id": "w1:t1",
        "cwd": root.to_string_lossy()
    }]);
    let (done, calls) = launch(
        panel,
        &[
            ("HERDR_WORKSPACE_ID", "w1"),
            ("HERDR_TAB_ID", "w1:t1"),
            ("HERDR_PANE_ID", "w1:p1"),
        ],
    );
    assert!(
        done.status.success(),
        "stderr: {}",
        String::from_utf8_lossy(&done.stderr)
    );
    let prefixes: Vec<(&str, &str)> = calls
        .iter()
        .map(|c| (c[0].as_str(), c[1].as_str()))
        .collect();
    assert_eq!(prefixes, vec![("pane", "list"), ("pane", "process-info")]);
}

#[test]
fn test_no_workspace_is_not_an_error() {
    let (done, calls) = launch(json!([]), &[]);
    assert!(done.status.success());
    assert!(done.stderr.is_empty());
    assert!(calls.is_empty());
}
