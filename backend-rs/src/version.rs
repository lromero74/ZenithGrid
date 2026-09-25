//! Git-derived version, mirroring system_router.get_git_version_cached():
//! `git describe --tags --always` in the repo root, cached for 30 seconds,
//! "dev" when git is unavailable.

use std::path::PathBuf;
use std::sync::Mutex;
use std::time::{Duration, Instant};

const VERSION_TTL: Duration = Duration::from_secs(30);

pub struct GitVersion {
    repo_root: PathBuf,
    cache: Mutex<Option<(Instant, String)>>,
}

impl GitVersion {
    pub fn new(repo_root: PathBuf) -> Self {
        GitVersion {
            repo_root,
            cache: Mutex::new(None),
        }
    }

    fn describe(&self) -> String {
        let out = std::process::Command::new("git")
            .args(["describe", "--tags", "--always"])
            .current_dir(&self.repo_root)
            .output();
        match out {
            Ok(o) if o.status.success() => String::from_utf8_lossy(&o.stdout).trim().to_string(),
            _ => "dev".to_string(),
        }
    }

    pub fn get(&self) -> String {
        let mut cache = self.cache.lock().expect("version cache poisoned");
        if let Some((at, v)) = cache.as_ref()
            && at.elapsed() < VERSION_TTL
            && !v.is_empty()
        {
            return v.clone();
        }
        let v = self.describe();
        *cache = Some((Instant::now(), v.clone()));
        v
    }
}
