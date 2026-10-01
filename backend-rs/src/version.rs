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
    latest_cache: Mutex<Option<(Instant, String)>>,
}

/// system_router.release_tags: only `vX.Y.Z` tags are app versions.
pub fn is_release_tag(tag: &str) -> bool {
    let Some(rest) = tag.strip_prefix('v') else {
        return false;
    };
    let parts: Vec<&str> = rest.split('.').collect();
    parts.len() == 3
        && parts
            .iter()
            .all(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit()))
}

impl GitVersion {
    pub fn new(repo_root: PathBuf) -> Self {
        GitVersion {
            repo_root,
            cache: Mutex::new(None),
            latest_cache: Mutex::new(None),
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

    pub fn repo_root(&self) -> &std::path::Path {
        &self.repo_root
    }

    fn git(&self, args: &[&str]) -> Option<std::process::Output> {
        std::process::Command::new("git")
            .args(args)
            .current_dir(&self.repo_root)
            .output()
            .ok()
    }

    /// get_latest_git_tag_cached(): newest local vX.Y.Z tag (30s cache),
    /// falling back to the current version.
    pub fn latest_release_tag(&self) -> String {
        let mut cache = self.latest_cache.lock().expect("latest tag cache poisoned");
        if let Some((at, v)) = cache.as_ref()
            && at.elapsed() < VERSION_TTL
            && !v.is_empty()
        {
            return v.clone();
        }
        let latest = self
            .git(&["tag", "--sort=-version:refname"])
            .filter(|o| o.status.success())
            .and_then(|o| {
                String::from_utf8_lossy(&o.stdout)
                    .lines()
                    .map(str::trim)
                    .find(|t| is_release_tag(t))
                    .map(str::to_string)
            });
        let v = match latest {
            Some(t) => t,
            None => {
                drop(cache);
                let current = self.get();
                cache = self.latest_cache.lock().expect("latest tag cache poisoned");
                current
            }
        };
        *cache = Some((Instant::now(), v.clone()));
        v
    }

    /// `git merge-base --is-ancestor a b`: Some(true/false), None on error.
    fn is_ancestor(&self, ancestor: &str, descendant: &str) -> Option<bool> {
        let out = self.git(&["merge-base", "--is-ancestor", ancestor, descendant])?;
        match out.status.code() {
            Some(0) => Some(true),
            Some(1) => Some(false),
            _ => None,
        }
    }

    /// system_router.is_update_available.
    pub fn is_update_available(&self, current: &str, latest: &str) -> bool {
        if latest.is_empty() || current == "dev" || latest == current {
            return false;
        }
        if let Some(head_behind) = self.is_ancestor("HEAD", latest) {
            return head_behind;
        }
        if self.is_ancestor(latest, "HEAD") == Some(true) {
            return false;
        }
        latest != current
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

#[cfg(test)]
mod tests {
    use super::is_release_tag;

    #[test]
    fn only_vxyz_tags_are_releases() {
        assert!(is_release_tag("v3.54.3"));
        assert!(is_release_tag("v10.0.12"));
        assert!(!is_release_tag("rust-0.1.0"));
        assert!(!is_release_tag("v1.8.0-trusted-devices"));
        assert!(!is_release_tag("v1.2"));
        assert!(!is_release_tag("v1..2"));
    }
}
