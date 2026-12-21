use std::collections::HashMap;
use std::env;
use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::os::unix::io::AsRawFd;
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::util::home_dir;

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct RetainedState {
    #[serde(default)]
    pub omo: bool,
    /// Map from base window key -> [pct, reset_ts_or_null, seen_at_ts]
    #[serde(default)]
    pub windows: HashMap<String, (f64, Option<f64>, f64)>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct CacheEntry {
    #[serde(default)]
    pub ts: f64,
    #[serde(default)]
    pub rows: Option<Vec<(String, Option<f64>, Option<f64>)>>,
    #[serde(default)]
    pub state: RetainedState,
    #[serde(default)]
    pub backoff_until: f64,
    #[serde(default)]
    pub failures: u32,
}

pub fn cache_dir() -> Option<PathBuf> {
    let uid = unsafe { libc::getuid() };
    let xdg_cache = env::var_os("XDG_CACHE_HOME")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(|| home_dir().join(".cache"));
    let runtime_dir = env::var_os("XDG_RUNTIME_DIR")
        .filter(|v| !v.is_empty())
        .map(PathBuf::from)
        .unwrap_or_else(env::temp_dir);

    let candidates = [
        xdg_cache.join("herdr-quota"),
        runtime_dir.join(format!("herdr-quota-{uid}")),
    ];

    for path in candidates {
        if fs::create_dir_all(&path).is_err() {
            continue;
        }
        let Ok(meta) = fs::symlink_metadata(&path) else {
            continue;
        };
        if meta.file_type().is_symlink() || meta.uid() != uid {
            continue;
        }
        if fs::set_permissions(&path, fs::Permissions::from_mode(0o700)).is_err() {
            continue;
        }
        return Some(path);
    }
    None
}

pub fn load_cache(path: &Path) -> CacheEntry {
    match fs::read_to_string(path) {
        Ok(text) => serde_json::from_str(&text).unwrap_or_default(),
        Err(_) => CacheEntry::default(),
    }
}

pub fn save_cache(path: &Path, payload: &CacheEntry) {
    let Some(name) = path.file_name().and_then(|s| s.to_str()) else {
        return;
    };
    let tmp = path.with_file_name(format!("{name}.{}.tmp", std::process::id()));
    let write_res = (|| -> std::io::Result<()> {
        let mut f = OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .mode(0o600)
            .open(&tmp)?;
        let data = serde_json::to_vec(payload)?;
        f.write_all(&data)?;
        f.flush()?;
        fs::rename(&tmp, path)?;
        Ok(())
    })();
    if write_res.is_err() {
        let _ = fs::remove_file(&tmp);
    }
}

pub struct FileLock {
    _file: File,
}

impl FileLock {
    pub fn acquire(path: &Path) -> Option<Self> {
        let file = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .mode(0o600)
            .open(path)
            .ok()?;
        unsafe {
            libc::flock(file.as_raw_fd(), libc::LOCK_EX);
        }
        Some(Self { _file: file })
    }
}
