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

/// Stable-channel pointer path (system_router._RELEASE_CHANNEL_PATH),
/// read from the fetched origin/main ref, never the checked-out tree.
const RELEASE_CHANNEL_PATH: &str = "deployment/release-channel.json";

/// system_router.read_release_channel's three states: Absent (git-level
/// failure, nothing verified earlier — legacy newest-tag behavior),
/// Broken (pointer read but invalid — offer nothing), Ok (the promoted
/// app tag). Absent is never retained; Ok/Broken are (see the sticky
/// field on GitVersion).
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum ChannelState {
    Absent,
    Broken,
    Ok(String),
}

/// Classify pointer content read from origin/main: Ok only when the
/// JSON parses and its `app` is a vX.Y.Z release tag; anything else is
/// Broken (mirrors the Python try/except around json.loads + the
/// release-tag match).
pub fn classify_channel_content(content: &str) -> ChannelState {
    let app = serde_json::from_str::<serde_json::Value>(content)
        .ok()
        .and_then(|v| {
            v.get("app")
                .and_then(serde_json::Value::as_str)
                .map(str::to_string)
        });
    match app {
        Some(app) if is_release_tag(&app) => ChannelState::Ok(app),
        _ => ChannelState::Broken,
    }
}

/// system_router.effective_latest_tag's cap, over an already-read
/// channel state: ONLY the exact promoted tag may be offered, and only
/// when the install has fetched it — a greatest-at-or-below rule would
/// implicitly promote every version the pointer skipped over,
/// including a deliberately held one.
pub fn cap_latest_tag(tags: &[String], current_version: &str, channel: &ChannelState) -> String {
    if tags.is_empty() {
        return current_version.to_string();
    }
    match channel {
        ChannelState::Absent => tags[0].clone(),
        ChannelState::Broken => current_version.to_string(),
        ChannelState::Ok(app) => {
            if tags.iter().any(|t| t == app) {
                app.clone()
            } else {
                current_version.to_string()
            }
        }
    }
}

pub struct GitVersion {
    repo_root: PathBuf,
    cache: Mutex<Option<(Instant, String)>>,
    latest_cache: Mutex<Option<(Instant, String)>>,
    diff_cache: Mutex<HashMap<(String, String), (Instant, bool)>>,
    /// Last channel state this process actually read (Ok or Broken).
    /// Once an install has seen the channel, a later git-level read
    /// failure retains that verified state instead of reverting to
    /// legacy newest-tag behavior (which could surface a held release);
    /// before the first successful read there is nothing to retain.
    /// Python: the `_channel_sticky` global in system_router.
    channel_sticky: Mutex<Option<ChannelState>>,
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
            channel_sticky: Mutex::new(None),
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

    /// system_router.read_release_channel: `git show
    /// origin/main:deployment/release-channel.json`. A successful read
    /// classifies the content (Ok/Broken) and retains it as this
    /// process's verified state; a git-level failure returns the
    /// retained state, or Absent when nothing was verified yet.
    fn read_release_channel(&self) -> ChannelState {
        let shown = self
            .git(&["show", &format!("origin/main:{RELEASE_CHANNEL_PATH}")])
            .filter(|o| o.status.success());
        match shown {
            Some(o) => {
                let state = classify_channel_content(&String::from_utf8_lossy(&o.stdout));
                if state == ChannelState::Broken {
                    tracing::warn!(
                        "release channel pointer on origin/main is invalid; offering no update"
                    );
                }
                *self.channel_sticky.lock().expect("channel sticky poisoned") = Some(state.clone());
                state
            }
            None => self
                .channel_sticky
                .lock()
                .expect("channel sticky poisoned")
                .clone()
                .unwrap_or(ChannelState::Absent),
        }
    }

    /// system_router.effective_latest_tag: newest tag an install may be
    /// offered, after the stable-channel cap. The channel is read only
    /// when there are tags to cap (Python's ordering).
    pub fn effective_latest_tag(&self, tags: &[String], current_version: &str) -> String {
        if tags.is_empty() {
            return current_version.to_string();
        }
        let channel = self.read_release_channel();
        cap_latest_tag(tags, current_version, &channel)
    }

    /// get_latest_git_tag_cached(): newest local vX.Y.Z tag (30s cache),
    /// capped by the stable-channel pointer (the channel read happens
    /// inside this computation — no separate cache or lock domain),
    /// falling back to the current version.
    pub fn latest_release_tag(&self) -> String {
        let mut cache = self.latest_cache.lock().expect("latest tag cache poisoned");
        if let Some((at, v)) = cache.as_ref()
            && at.elapsed() < VERSION_TTL
            && !v.is_empty()
        {
            return v.clone();
        }
        let tags: Vec<String> = self
            .git(&["tag", "--sort=-version:refname"])
            .filter(|o| o.status.success())
            .map(|o| {
                String::from_utf8_lossy(&o.stdout)
                    .lines()
                    .map(str::trim)
                    .filter(|t| is_release_tag(t))
                    .map(str::to_string)
                    .collect()
            })
            .unwrap_or_default();
        let v = if tags.is_empty() {
            drop(cache);
            let current = self.get();
            cache = self.latest_cache.lock().expect("latest tag cache poisoned");
            current
        } else {
            let current = self.get();
            self.effective_latest_tag(&tags, &current)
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

    use super::{
        ChannelState, GitVersion, cap_latest_tag, classify_channel_content, is_release_tag,
    };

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

    /// Temp repo whose refs/remotes/origin/main carries a
    /// deployment/release-channel.json with `channel` content (none when
    /// `channel` is None), plus the given release tags.
    fn temp_repo_with_channel(tags: &[&str], channel: Option<&str>) -> tempfile::TempDir {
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
        if let Some(content) = channel {
            let path = dir.path().join("deployment/release-channel.json");
            std::fs::create_dir_all(path.parent().expect("parent")).expect("mkdir");
            std::fs::write(&path, content).expect("write channel");
        }
        git(&["add", "."]);
        git(&["commit", "-qm", "c1"]);
        for tag in tags {
            git(&["tag", tag]);
        }
        git(&["update-ref", "refs/remotes/origin/main", "HEAD"]);
        dir
    }

    #[test]
    fn latest_tag_applies_channel_cap() {
        // Mirror of Python test_latest_tag_cached_applies_channel_cap:
        // pointer promotes v5.0.19 while v5.0.20 is fetched locally.
        let dir = temp_repo_with_channel(
            &["v5.0.20", "v5.0.19", "v5.0.18"],
            Some(r#"{"app": "v5.0.19"}"#),
        );
        let v = GitVersion::new(dir.path().to_path_buf());
        assert_eq!(v.latest_release_tag(), "v5.0.19");
    }

    // --- TestReleaseChannel parity case table (Python
    // backend/tests/routers/test_system_router.py). The pure cap and
    // classifier cases mirror the monkeypatched-read tests; the read
    // cases use real temp repos whose refs/remotes/origin/main carries
    // (or loses) the pointer file.

    fn channel_tags() -> Vec<String> {
        vec!["v5.0.20".into(), "v5.0.19".into(), "v5.0.18".into()]
    }

    #[test]
    fn absent_channel_keeps_newest_tag() {
        assert_eq!(
            cap_latest_tag(&channel_tags(), "v5.0.19", &ChannelState::Absent),
            "v5.0.20"
        );
    }

    #[test]
    fn channel_caps_latest_at_promoted_version() {
        assert_eq!(
            cap_latest_tag(
                &channel_tags(),
                "v5.0.18",
                &ChannelState::Ok("v5.0.19".into())
            ),
            "v5.0.19"
        );
    }

    #[test]
    fn channel_never_names_an_unfetched_tag() {
        assert_eq!(
            cap_latest_tag(
                &channel_tags(),
                "v5.0.19",
                &ChannelState::Ok("v5.0.21".into())
            ),
            "v5.0.19"
        );
    }

    #[test]
    fn channel_skipping_a_held_version_never_offers_it() {
        // Regression (external review, Dec 19): the pointer promotes
        // v5.0.21, jumping over HELD v5.0.20. An install that fetched
        // v5.0.20 but not v5.0.21 must NOT be offered v5.0.20.
        assert_eq!(
            cap_latest_tag(
                &channel_tags(),
                "v5.0.19",
                &ChannelState::Ok("v5.0.21".into())
            ),
            "v5.0.19"
        );
    }

    #[test]
    fn channel_below_every_local_tag_offers_nothing() {
        assert_eq!(
            cap_latest_tag(
                &channel_tags(),
                "v5.0.19",
                &ChannelState::Ok("v5.0.10".into())
            ),
            "v5.0.19"
        );
    }

    #[test]
    fn broken_channel_offers_nothing() {
        assert_eq!(
            cap_latest_tag(&channel_tags(), "v5.0.19", &ChannelState::Broken),
            "v5.0.19"
        );
    }

    #[test]
    fn no_tags_returns_current() {
        assert_eq!(
            cap_latest_tag(&[], "v5.0.19", &ChannelState::Absent),
            "v5.0.19"
        );
        let v = GitVersion::new(workspace_root());
        assert_eq!(v.effective_latest_tag(&[], "v5.0.19"), "v5.0.19");
    }

    #[test]
    fn channel_read_missing_ref_is_absent() {
        let dir = temp_repo(&["v5.0.1"], 0);
        let v = GitVersion::new(dir.path().to_path_buf());
        assert_eq!(v.read_release_channel(), ChannelState::Absent);
    }

    #[test]
    fn channel_read_spawn_failure_is_absent() {
        // Not a git repo at all: git show fails at the git level.
        let dir = tempfile::tempdir().expect("tempdir");
        let v = GitVersion::new(dir.path().to_path_buf());
        assert_eq!(v.read_release_channel(), ChannelState::Absent);
    }

    #[test]
    fn channel_read_valid_pointer_is_ok() {
        let dir = temp_repo_with_channel(
            &["v5.0.19"],
            Some(r#"{"app": "v5.0.19", "installer": "installer-v5.0.18"}"#),
        );
        let v = GitVersion::new(dir.path().to_path_buf());
        assert_eq!(v.read_release_channel(), ChannelState::Ok("v5.0.19".into()));
    }

    #[test]
    fn channel_read_malformed_json_is_broken() {
        assert_eq!(classify_channel_content("not json"), ChannelState::Broken);
        let dir = temp_repo_with_channel(&["v5.0.19"], Some("not json"));
        let v = GitVersion::new(dir.path().to_path_buf());
        assert_eq!(v.read_release_channel(), ChannelState::Broken);
    }

    #[test]
    fn channel_read_non_release_app_is_broken() {
        assert_eq!(
            classify_channel_content(r#"{"app": "rust-0.9.92"}"#),
            ChannelState::Broken
        );
    }

    fn drop_origin_main(dir: &std::path::Path) {
        let out = std::process::Command::new("git")
            .args(["update-ref", "-d", "refs/remotes/origin/main"])
            .current_dir(dir)
            .output()
            .expect("git runs");
        assert!(out.status.success());
    }

    #[test]
    fn channel_read_failure_after_ok_read_retains_promotion() {
        let dir = temp_repo_with_channel(&["v5.0.19"], Some(r#"{"app": "v5.0.19"}"#));
        let v = GitVersion::new(dir.path().to_path_buf());
        assert_eq!(v.read_release_channel(), ChannelState::Ok("v5.0.19".into()));
        drop_origin_main(dir.path());
        assert_eq!(v.read_release_channel(), ChannelState::Ok("v5.0.19".into()));
    }

    #[test]
    fn channel_read_failure_after_broken_read_retains_broken() {
        let dir = temp_repo_with_channel(&["v5.0.19"], Some("not json"));
        let v = GitVersion::new(dir.path().to_path_buf());
        assert_eq!(v.read_release_channel(), ChannelState::Broken);
        drop_origin_main(dir.path());
        assert_eq!(v.read_release_channel(), ChannelState::Broken);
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
