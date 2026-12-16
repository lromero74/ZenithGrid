//! Git-derived version, mirroring system_router.get_git_version_cached():
//! `git describe --tags --always` scoped to vX.Y.Z release tags
//! (--match/--exclude, so rust-* and frontend rc tags sharing a commit
//! never become the app version) in the repo root, cached for 30 seconds,
//! "dev" when git is unavailable.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Mutex;
use std::time::{Duration, Instant};

const VERSION_TTL: Duration = Duration::from_secs(30);

pub struct GitVersion {
    repo_root: PathBuf,
    cache: Mutex<Option<(Instant, String)>>,
    latest_cache: Mutex<Option<(Instant, String)>>,
    diff_cache: Mutex<HashMap<(String, String), (Instant, bool)>>,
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
            diff_cache: Mutex::new(HashMap::new()),
        }
    }

    fn describe(&self) -> String {
        let out = std::process::Command::new("git")
            .args([
                "describe",
                "--tags",
                "--always",
                "--match",
                "v[0-9]*.[0-9]*.[0-9]*",
                "--exclude",
                "*-*",
            ])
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

    /// Whether `current..latest` touches `backend/` or `backend-rs/`.
    /// `git diff --quiet` exits 1 when the range differs, 0 when empty;
    /// any other outcome (error, unknown exit code) fails open to true,
    /// preserving the pre-fix banner verdict. Results are TTL-cached per
    /// (current, latest) pair like `latest_release_tag`.
    pub fn backend_diff_nonempty(&self, current: &str, latest: &str) -> bool {
        let key = (current.to_string(), latest.to_string());
        {
            let cache = self.diff_cache.lock().expect("backend diff cache poisoned");
            if let Some((at, v)) = cache.get(&key)
                && at.elapsed() < VERSION_TTL
            {
                return *v;
            }
        }
        let nonempty = match self.git(&[
            "diff",
            "--quiet",
            current,
            latest,
            "--",
            "backend",
            "backend-rs",
        ]) {
            Some(o) => !o.status.success(),
            None => true,
        };
        self.diff_cache
            .lock()
            .expect("backend diff cache poisoned")
            .insert(key, (Instant::now(), nonempty));
        nonempty
    }

    /// system_router.is_update_available.
    pub fn is_update_available(&self, current: &str, latest: &str) -> bool {
        if latest.is_empty() || current == "dev" || latest == current {
            return false;
        }
        if let Some(head_behind) = self.is_ancestor("HEAD", latest) {
            return head_behind && self.backend_diff_nonempty(current, latest);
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
    use std::path::PathBuf;

    use super::{GitVersion, is_release_tag};

    fn workspace_root() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR"))
            .parent()
            .expect("backend-rs has a parent dir")
            .to_path_buf()
    }

    #[test]
    fn frontend_only_tag_has_no_backend_diff() {
        // v3.62.2 is frontend-only: no backend/ or backend-rs/ changes since
        // v3.62.1, so a backend on v3.62.1 has nothing to update to.
        let v = GitVersion::new(workspace_root());
        assert!(!v.backend_diff_nonempty("v3.62.1", "v3.62.2"));
    }

    #[test]
    fn backend_tag_has_backend_diff() {
        // v3.62.1 ships backend changes (migration 109 + engine): the update
        // banner must still fire for real backend releases.
        let v = GitVersion::new(workspace_root());
        assert!(v.backend_diff_nonempty("v3.62.0", "v3.62.1"));
    }

    fn temp_repo(tags: &[&str], extra_commits: usize) -> tempfile::TempDir {
        let dir = tempfile::tempdir().expect("tempdir");
        let git = |args: &[&str]| {
            let out = std::process::Command::new("git")
                .args(args)
                .current_dir(dir.path())
                .output()
                .expect("git runs");
            assert!(
                out.status.success(),
                "git {args:?}: {}",
                String::from_utf8_lossy(&out.stderr)
            );
        };
        git(&["init", "-q"]);
        git(&["config", "user.email", "t@t"]);
        git(&["config", "user.name", "t"]);
        std::fs::write(dir.path().join("f.txt"), "x").expect("write");
        git(&["add", "."]);
        git(&["commit", "-qm", "c1"]);
        for tag in tags {
            git(&["tag", tag]);
        }
        for i in 0..extra_commits {
            std::fs::write(dir.path().join(format!("f{i}.txt")), "y").expect("write");
            git(&["add", "."]);
            git(&["commit", "-qm", "later"]);
        }
        dir
    }

    #[test]
    fn multi_tag_commit_reports_release_tag() {
        let dir = temp_repo(&["v5.0.1", "rust-0.9.86", "frontend-v5.0.0-rc.7"], 0);
        let v = GitVersion::new(dir.path().to_path_buf());
        assert_eq!(v.get(), "v5.0.1");
    }

    #[test]
    fn post_tag_commit_reports_release_distance() {
        let dir = temp_repo(&["v5.0.1", "rust-0.9.86"], 1);
        let v = GitVersion::new(dir.path().to_path_buf());
        assert!(v.get().starts_with("v5.0.1-1-g"), "got {}", v.get());
    }

    #[test]
    fn rust_only_repo_falls_back_to_sha() {
        let dir = temp_repo(&["rust-0.9.86"], 0);
        let v = GitVersion::new(dir.path().to_path_buf());
        let got = v.get();
        let sha = std::process::Command::new("git")
            .args(["rev-parse", "HEAD"])
            .current_dir(dir.path())
            .output()
            .expect("git runs");
        let sha = String::from_utf8_lossy(&sha.stdout).trim().to_string();
        assert!(
            sha.starts_with(&got) && got.len() >= 7,
            "got {got} for {sha}"
        );
        assert!(!got.starts_with("rust-"));
    }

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
