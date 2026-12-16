#!/usr/bin/env python3
"""
Zenith Grid Update Script
=========================

Automated update script for production deployments.
Handles:
- Git pull to fetch latest changes
- Service shutdown (backend and frontend)
- Database backup
- Running all migrations
- pip install (when requirements.txt changes)
- npm install (when package.json/package-lock.json changes)
- Service restart (backend and frontend)

Usage:
  python3 update.py                # Full update with confirmation prompts
  python3 update.py --yes          # Skip confirmation prompts
  python3 update.py --no-backup    # Skip database backup (not recommended)
  python3 update.py --skip-pull    # Skip git pull (useful if already pulled manually)
  python3 update.py --dry-run      # Show what would be done without executing
  python3 update.py --preview      # Preview incoming changes (commits) before pulling
  python3 update.py --preview -d   # Preview with file diffs
  python3 update.py --changelog    # Show changelog for last 5 versions
  python3 update.py --changelog 10 # Show changelog for last 10 versions
  python3 update.py --changelog v0.86.0  # Show what changed in v0.86.0
  python3 update.py --changelog 2026-03-28  # Show versions tagged since a date
  python3 update.py --help         # Show help
"""

import argparse
import os
import platform
import re
import shutil
import shlex
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


# Color codes for terminal output
class Colors:
    HEADER = '\033[95m'
    BLUE = '\033[94m'
    CYAN = '\033[96m'
    GREEN = '\033[92m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    ENDC = '\033[0m'
    BOLD = '\033[1m'


def print_header(text):
    print(f"\n{Colors.HEADER}{Colors.BOLD}{'=' * 60}{Colors.ENDC}")
    print(f"{Colors.HEADER}{Colors.BOLD}{text.center(60)}{Colors.ENDC}")
    print(f"{Colors.HEADER}{Colors.BOLD}{'=' * 60}{Colors.ENDC}\n")


def print_step(step_num, text):
    print(f"{Colors.CYAN}{Colors.BOLD}[Step {step_num}]{Colors.ENDC} {text}")


def print_success(text):
    print(f"{Colors.GREEN}  ✓ {text}{Colors.ENDC}")


def print_warning(text):
    print(f"{Colors.YELLOW}  ⚠ {text}{Colors.ENDC}")


def print_error(text):
    print(f"{Colors.RED}  ✗ {text}{Colors.ENDC}")


def print_info(text):
    print(f"{Colors.BLUE}  ℹ {text}{Colors.ENDC}")


def detect_os():
    """Detect the operating system."""
    system = platform.system().lower()
    if system == 'darwin':
        return 'mac'
    elif system == 'linux':
        return 'linux'
    else:
        return 'unknown'


def redact_secrets(text):
    """Mask passwords embedded in URLs (scheme://user:password@host).

    Used so a failing command (or its captured output) can never print a
    database credential to the terminal or CI log. Returns the input
    unchanged when it is not a string.
    """
    if not isinstance(text, str) or not text:
        return text
    return re.sub(r'(://[^/:@\s]+:)[^@\s]+(@)', r'\1***\2', text)


def run_command(cmd, cwd=None, capture_output=False, check=True, env=None, quiet=False):
    """Run a shell command and return the result.

    env: optional environment mapping for the subprocess. When None the
    current process environment is inherited.

    The command string is never printed verbatim: failure output goes
    through redact_secrets() so embedded credentials cannot leak into logs.
    quiet=True also suppresses the failure report (for probes where a
    non-zero exit is routine, e.g. "is HEAD on a tag?").
    """
    try:
        result = subprocess.run(
            cmd,
            shell=True,
            cwd=cwd,
            capture_output=capture_output,
            text=True,
            check=check,
            env=env
        )
        return result
    except subprocess.CalledProcessError as e:
        if capture_output and not quiet:
            print_error(f"Command failed: {redact_secrets(cmd) if isinstance(cmd, str) else cmd}")
            if e.stdout:
                print(f"  stdout: {redact_secrets(e.stdout)}")
            if e.stderr:
                print(f"  stderr: {redact_secrets(e.stderr)}")
        raise


@dataclass(frozen=True)
class DatabaseConfig:
    """Database target discovered from backend/.env."""

    backend: str
    url: str
    sqlite_path: Path | None = None


def read_backend_env(project_root):
    """Read backend/.env as simple KEY=VALUE pairs without requiring python-dotenv."""
    env_path = project_root / 'backend' / '.env'
    values = {}
    if not env_path.exists():
        return values

    for raw_line in env_path.read_text(encoding='utf-8').splitlines():
        line = raw_line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        value = value.strip().strip('"').strip("'")
        values[key.strip()] = value
    return values


def resolve_sqlite_path(database_url, backend_dir):
    """Resolve a SQLAlchemy SQLite URL relative to backend/."""
    raw_path = database_url.split('://', 1)[1]
    if raw_path.startswith('//'):
        return Path(raw_path[1:]).expanduser()

    if raw_path.startswith('/'):
        raw_path = raw_path[1:]

    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = backend_dir / path
    return path


def get_database_config(project_root):
    """Determine configured database backend and concrete target."""
    backend_dir = project_root / 'backend'
    env_values = read_backend_env(project_root)
    database_url = env_values.get('DATABASE_URL') or os.environ.get(
        'DATABASE_URL',
        'sqlite+aiosqlite:///./trading.db',
    )

    url_lower = database_url.lower()
    if url_lower.startswith('sqlite'):
        return DatabaseConfig(
            backend='sqlite',
            url=database_url,
            sqlite_path=resolve_sqlite_path(database_url, backend_dir),
        )
    if url_lower.startswith('postgresql') or url_lower.startswith('postgres'):
        return DatabaseConfig(backend='postgres', url=database_url)

    raise ValueError(f"Unsupported DATABASE_URL backend: {redact_secrets(database_url)}")


def postgres_dump_url(database_url):
    """Convert SQLAlchemy PostgreSQL driver URLs to pg_dump-compatible URLs."""
    return (
        database_url
        .replace('postgresql+asyncpg://', 'postgresql://', 1)
        .replace('postgresql+psycopg2://', 'postgresql://', 1)
    )


def pg_dump_url_and_env(dump_url, base_env=None):
    """Split a pg_dump URL into a password-free URL plus environment.

    Returns (safe_url, env) where the password (if any) is moved out of the
    command line into PGPASSWORD, so it never appears in the process table
    (`ps aux`) or in failure logs. URLs without a password pass through
    unchanged with no PGPASSWORD set.
    """
    from urllib.parse import unquote, urlsplit, urlunsplit

    parts = urlsplit(dump_url)
    if not parts.password:
        return dump_url, dict(base_env or os.environ)
    netloc = parts.hostname or ''
    if parts.port:
        netloc += f":{parts.port}"
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    safe_url = urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
    env = dict(base_env or os.environ)
    # urlsplit leaves percent-encoding intact, but PGPASSWORD needs the raw
    # password: without this, passwords containing @, : or / stay encoded
    # (p%40ss%3Aw0rd) and pg_dump auth fails where the old inline URL worked.
    env['PGPASSWORD'] = unquote(parts.password)
    return safe_url, env


def validate_database_target(project_root):
    """Fail fast if the configured DB target cannot be identified safely."""
    try:
        db_config = get_database_config(project_root)
    except ValueError as exc:
        print_error(str(exc))
        return None

    if db_config.backend == 'sqlite':
        if not db_config.sqlite_path or not db_config.sqlite_path.exists():
            print_error(
                "Configured SQLite database not found: "
                f"{db_config.sqlite_path or '(unknown)'}"
            )
            return None
    return db_config


def get_service_commands(os_type, project_root):
    """Get the service management commands based on OS for both backend and frontend."""
    if os_type == 'linux':
        return {
            'backend': {
                'stop': 'sudo systemctl stop trading-bot-backend',
                'start': 'sudo systemctl start trading-bot-backend',
                'restart': 'sudo systemctl restart trading-bot-backend',
                'status': 'sudo systemctl status trading-bot-backend --no-pager',
                'exists': 'systemctl list-unit-files | grep -q trading-bot-backend',
            },
            'frontend': {
                'stop': 'sudo systemctl stop trading-bot-frontend',
                'start': 'sudo systemctl start trading-bot-frontend',
                'restart': 'sudo systemctl restart trading-bot-frontend',
                'status': 'sudo systemctl status trading-bot-frontend --no-pager',
                'exists': 'systemctl list-unit-files | grep -q trading-bot-frontend',
            },
        }
    elif os_type == 'mac':
        backend_plist = 'com.zenithgrid.backend'
        frontend_plist = 'com.zenithgrid.frontend'
        return {
            'backend': {
                'stop': f'launchctl unload ~/Library/LaunchAgents/{backend_plist}.plist 2>/dev/null || true',
                'start': f'launchctl load ~/Library/LaunchAgents/{backend_plist}.plist',
                'restart': (
                    f'launchctl unload ~/Library/LaunchAgents/{backend_plist}.plist 2>/dev/null; '
                    f'launchctl load ~/Library/LaunchAgents/{backend_plist}.plist'
                ),
                'status': f'launchctl list | grep {backend_plist} || echo "Service not running"',
                'exists': f'test -f ~/Library/LaunchAgents/{backend_plist}.plist',
            },
            'frontend': {
                'stop': f'launchctl unload ~/Library/LaunchAgents/{frontend_plist}.plist 2>/dev/null || true',
                'start': f'launchctl load ~/Library/LaunchAgents/{frontend_plist}.plist',
                'restart': (
                    f'launchctl unload ~/Library/LaunchAgents/{frontend_plist}.plist 2>/dev/null; '
                    f'launchctl load ~/Library/LaunchAgents/{frontend_plist}.plist'
                ),
                'status': f'launchctl list | grep {frontend_plist} || echo "Service not running"',
                'exists': f'test -f ~/Library/LaunchAgents/{frontend_plist}.plist',
            },
        }
    else:
        return None


def service_exists(service_commands, project_root):
    """Check if a service exists on the system."""
    try:
        run_command(service_commands['exists'], cwd=project_root, capture_output=True, check=True)
        return True
    except subprocess.CalledProcessError:
        return False


def get_sorted_tags(project_root):
    """Get all version tags sorted in proper semantic version order."""
    result = run_command('git tag', cwd=project_root, capture_output=True)
    if not result.stdout:
        return []

    tags = [t.strip() for t in result.stdout.strip().split('\n') if t.strip().startswith('v')]

    # Sort using semantic versioning (split by . and compare numerically)
    def version_key(tag):
        # Remove 'v' prefix and split by '.'
        version = tag.lstrip('v')
        parts = []
        for part in version.split('.'):
            # Handle parts with non-numeric suffixes like '1-beta'
            match = re.match(r'^(\d+)', part)
            if match:
                parts.append(int(match.group(1)))
            else:
                parts.append(0)
        return parts

    return sorted(tags, key=version_key)


def get_current_version(project_root):
    """Get the current installed version (most recent tag on HEAD or description).

    Returns:
        tuple: (version_string, is_exact_tag)
               is_exact_tag is True if HEAD is exactly at a tag
    """
    # Try to get exact tag at HEAD
    result = run_command(
        'git describe --tags --exact-match HEAD 2>/dev/null',
        cwd=project_root,
        capture_output=True,
        check=False
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip(), True

    # Get describe (tag + commits since)
    result = run_command(
        'git describe --tags --always 2>/dev/null',
        cwd=project_root,
        capture_output=True,
        check=False
    )
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip(), False

    return "unknown", False


def show_changelog(project_root, changelog_arg):
    """Show changelog between version tags.

    Args:
        project_root: Path to project root
        changelog_arg: Either a number (show last N versions), a version string (show that version),
                      a date (show versions tagged on/after YYYY-MM-DD), or None (default to last 5 versions)
    """
    print_header("Changelog")

    # Fetch from remote to get latest tags
    print_info("Fetching latest from remote...")
    run_command('git fetch origin --tags', cwd=project_root, capture_output=True, check=False)

    # Get latest version from remote
    try:
        latest_tag_result = run_command(
            'git tag --sort=-v:refname | head -1',
            cwd=project_root,
            capture_output=True,
            check=False
        )
        latest_version = latest_tag_result.stdout.strip() if latest_tag_result.stdout else "unknown"
    except Exception:
        latest_version = "unknown"

    # Show installed version
    current_version, is_exact = get_current_version(project_root)

    print(f"Latest: {Colors.CYAN}{Colors.BOLD}{latest_version}{Colors.ENDC}")

    # Determine how far behind we are (count versions between installed and latest)
    versions_behind = 0
    try:
        tags = get_sorted_tags(project_root)
        if current_version in tags and latest_version in tags:
            current_idx = tags.index(current_version)
            latest_idx = tags.index(latest_version)
            versions_behind = current_idx - latest_idx  # Sorted newest first
    except Exception:
        pass

    # Choose color based on how far behind
    if current_version == latest_version:
        installed_color = Colors.GREEN  # Up to date
    elif versions_behind <= 2:
        installed_color = Colors.YELLOW  # 1-2 versions behind
    elif versions_behind <= 5:
        installed_color = '\033[38;5;208m'  # Orange (ANSI 256 color) - 3-5 versions behind
    else:
        installed_color = Colors.RED  # Red - 6+ versions behind

    if is_exact:
        print(f"Installed: {installed_color}{Colors.BOLD}{current_version}{Colors.ENDC}")
    else:
        print(
            f"Installed: {installed_color}{Colors.BOLD}{current_version}{Colors.ENDC} "
            f"{Colors.YELLOW}(uncommitted changes){Colors.ENDC}"
        )

    # Check if updates available and show brief message
    try:
        result = run_command(
            'git log --oneline HEAD..origin/main',
            cwd=project_root,
            capture_output=True,
            check=False
        )
        unpulled_commits = result.stdout.strip() if result.stdout else ''

        if unpulled_commits:
            commit_count = len(unpulled_commits.split('\n'))
            print()
            print(
                f"{Colors.YELLOW}📦 {commit_count} update(s) available - "
                f"run 'python3 update.py' to apply{Colors.ENDC}"
            )
    except Exception:
        pass  # Ignore errors checking for unpulled changes

    tags = get_sorted_tags(project_root)
    if len(tags) < 2:
        print_error("Not enough tags to show changelog (need at least 2)")
        return

    # Determine what to show based on argument
    if changelog_arg is None or changelog_arg == '':
        # Default: show last 5 versions
        num_versions = 5
        tags_to_show = tags[-num_versions:] if len(tags) >= num_versions else tags
    elif changelog_arg.isdigit():
        # Show last N versions
        num_versions = int(changelog_arg)
        tags_to_show = tags[-num_versions:] if len(tags) >= num_versions else tags
    elif changelog_arg.startswith('v'):
        # Show specific version
        if changelog_arg not in tags:
            print_error(f"Tag '{changelog_arg}' not found")
            print_info(f"Available tags: {', '.join(tags[-10:])}")
            return
        # Find this tag and the previous one
        tag_idx = tags.index(changelog_arg)
        if tag_idx == 0:
            print_warning(f"{changelog_arg} is the first tag - no previous version to compare")
            return
        tags_to_show = [tags[tag_idx - 1], changelog_arg]
    elif re.match(r'^\d{4}-\d{2}-\d{2}$', changelog_arg):
        # Show all versions tagged on/after a date, e.g. 2026-03-28.
        # The preceding tag is included as the lower bound so the first
        # shown version lists its full commit range (it is not rendered).
        try:
            since_date = datetime.strptime(changelog_arg, '%Y-%m-%d').date().isoformat()
        except ValueError:
            print_error(f"Invalid changelog date: {changelog_arg} (use YYYY-MM-DD)")
            return
        dated = []
        for tag in tags:
            date_result = run_command(
                f'git log -1 --format="%as" {tag}',
                cwd=project_root,
                capture_output=True,
                check=False
            )
            tag_day = date_result.stdout.strip() if date_result.stdout else ''
            dated.append((tag, tag_day))
        in_range = [(tag, day) for tag, day in dated if day and day >= since_date]
        if not in_range:
            print_warning(f"No versions tagged on/after {since_date}")
            return
        first_idx = tags.index(in_range[0][0])
        if first_idx == 0:
            # Range starts at the first tag ever: no lower bound exists.
            # None tells the render loop to list the version's full history.
            tags_to_show = [None] + [tag for tag, _day in in_range]
        else:
            tags_to_show = tags[first_idx - 1:first_idx] + [tag for tag, _day in in_range]
    else:
        print_error(f"Invalid changelog argument: {changelog_arg}")
        print_info("Use a number (e.g., 10), a version (e.g., v0.86.0), or a date (e.g., 2026-03-28)")
        return

    print(f"{Colors.HEADER}{Colors.BOLD}Version History:{Colors.ENDC}")
    print()

    # Show commits between consecutive tags (newest first).
    # A None lower bound (date range starting at the first tag ever) lists
    # that version's full reachable history.
    for i in range(len(tags_to_show) - 1, 0, -1):
        prev_tag = tags_to_show[i - 1]
        curr_tag = tags_to_show[i]

        # Get commits between these tags
        rev_range = curr_tag if prev_tag is None else f'{prev_tag}..{curr_tag}'
        result = run_command(
            f'git log --format="%s" {rev_range}',
            cwd=project_root,
            capture_output=True,
            check=False
        )

        # Get tag date
        date_result = run_command(
            f'git log -1 --format="%ai" {curr_tag}',
            cwd=project_root,
            capture_output=True,
            check=False
        )
        # Format: YYYY-MM-DD HH:MM (first 16 chars of ISO 8601)
        tag_date = date_result.stdout.strip()[:16] if date_result.stdout else ''

        # Mark installed version in the list
        is_installed = (curr_tag == current_version)
        marker = f" {Colors.GREEN}← installed{Colors.ENDC}" if is_installed else ""

        print(f"{Colors.CYAN}{Colors.BOLD}{curr_tag}{Colors.ENDC}", end='')
        if tag_date:
            print(f" {Colors.BLUE}({tag_date}){Colors.ENDC}{marker}")
        else:
            print(f"{marker}")

        if result.stdout:
            seen_subjects = set()
            for line in result.stdout.strip().split('\n'):
                subject = line.strip()
                if subject and subject not in seen_subjects:
                    # Skip bare merge commits (e.g. "Merge branch 'feature/x' into main")
                    if subject.startswith('Merge ') and '/' in subject.split(':')[0]:
                        continue
                    seen_subjects.add(subject)
                    print(f"  {Colors.YELLOW}•{Colors.ENDC} {subject}")
        else:
            print(f"  {Colors.BLUE}(no commits){Colors.ENDC}")
        print()


def preview_incoming_changes(project_root, show_diff=False):
    """Preview commits and optionally diffs before pulling.

    Returns:
        bool: True if there are incoming changes, False if already up to date
    """
    print_header("Preview Incoming Changes")

    try:
        # Fetch latest from remote without merging
        print_info("Fetching from remote...")
        run_command('git fetch origin', cwd=project_root, capture_output=True)

        # Get current HEAD and remote HEAD
        current = run_command('git rev-parse HEAD', cwd=project_root, capture_output=True)
        current_hash = current.stdout.strip()

        remote = run_command('git rev-parse origin/main', cwd=project_root, capture_output=True)
        remote_hash = remote.stdout.strip()

        if current_hash == remote_hash:
            print_success("Already up to date - no new commits")
            return False

        # Show commit log
        print()
        print(f"{Colors.CYAN}{Colors.BOLD}Commits since last pull:{Colors.ENDC}")
        print()

        result = run_command(
            'git log --oneline HEAD..origin/main',
            cwd=project_root,
            capture_output=True
        )

        if result.stdout:
            commit_count = len(result.stdout.strip().split('\n'))
            for line in result.stdout.strip().split('\n'):
                print(f"  {Colors.YELLOW}•{Colors.ENDC} {line}")
            print()
            print_info(f"Total: {commit_count} commit(s)")

        # Show file summary
        print()
        print(f"{Colors.CYAN}{Colors.BOLD}Files changed:{Colors.ENDC}")
        print()

        result = run_command(
            'git diff --stat HEAD..origin/main',
            cwd=project_root,
            capture_output=True
        )

        if result.stdout:
            for line in result.stdout.strip().split('\n'):
                print(f"  {line}")

        # Optionally show full diff
        if show_diff:
            print()
            print(f"{Colors.CYAN}{Colors.BOLD}Full diff:{Colors.ENDC}")
            print()

            result = run_command(
                'git diff HEAD..origin/main',
                cwd=project_root,
                capture_output=True
            )

            if result.stdout:
                for line in result.stdout.split('\n'):
                    # Colorize diff output
                    if line.startswith('+') and not line.startswith('+++'):
                        print(f"{Colors.GREEN}{line}{Colors.ENDC}")
                    elif line.startswith('-') and not line.startswith('---'):
                        print(f"{Colors.RED}{line}{Colors.ENDC}")
                    elif line.startswith('@@'):
                        print(f"{Colors.CYAN}{line}{Colors.ENDC}")
                    elif line.startswith('diff '):
                        print(f"\n{Colors.BOLD}{line}{Colors.ENDC}")
                    else:
                        print(line)

        print()
        return True

    except subprocess.CalledProcessError as e:
        print_error(f"Failed to preview changes: {e.stderr if e.stderr else str(e)}")
        return False


def check_npm_changes(changed_files):
    """Check if npm dependencies need to be reinstalled.

    Args:
        changed_files: List of file paths that changed

    Returns:
        bool: True if package.json or package-lock.json changed
    """
    npm_files = {'frontend/package.json', 'frontend/package-lock.json'}
    for filepath in changed_files:
        filepath = filepath.replace('\\', '/')
        if filepath in npm_files:
            return True
    return False


def check_pip_changes(changed_files):
    """Check if pip dependencies need to be reinstalled.

    Args:
        changed_files: List of file paths that changed

    Returns:
        bool: True if requirements.txt changed
    """
    pip_files = {'backend/requirements.txt', 'requirements.txt'}
    for filepath in changed_files:
        filepath = filepath.replace('\\', '/')
        if filepath in pip_files:
            return True
    return False


def install_npm_dependencies(project_root, dry_run=False):
    """Install npm dependencies in the frontend directory.

    Args:
        project_root: Path to project root
        dry_run: If True, only show what would be done

    Returns:
        bool: True if successful
    """
    frontend_dir = project_root / 'frontend'
    if not frontend_dir.exists():
        print_warning("Frontend directory not found - skipping npm install")
        return True

    package_json = frontend_dir / 'package.json'
    if not package_json.exists():
        print_warning("package.json not found - skipping npm install")
        return True

    if dry_run:
        print_info("DRY RUN: Would run 'npm install' in frontend/")
        return True

    try:
        print_info("Running npm install...")
        result = run_command('npm install', cwd=frontend_dir, capture_output=True)
        if result.stdout:
            # Show summary line (last line usually has the summary)
            lines = result.stdout.strip().split('\n')
            for line in lines[-3:]:  # Show last 3 lines
                if line.strip():
                    print_info(f"  {line.strip()}")
        print_success("npm dependencies installed")
        return True
    except subprocess.CalledProcessError as e:
        print_error(f"npm install failed: {e.stderr if e.stderr else str(e)}")
        return False


def build_frontend(project_root, dry_run=False):
    """Build frontend for production using vite build.

    Args:
        project_root: Path to project root
        dry_run: If True, only show what would be done

    Returns:
        bool: True if successful
    """
    frontend_dir = project_root / 'frontend'
    if not frontend_dir.exists():
        print_warning("Frontend directory not found - skipping build")
        return True

    if dry_run:
        print_info("DRY RUN: Would run 'npx vite build' in frontend/")
        return True

    try:
        print_info("Building frontend for production...")
        result = run_command('npx vite build', cwd=frontend_dir, capture_output=True)
        if result.stdout:
            lines = result.stdout.strip().split('\n')
            for line in lines[-3:]:
                if line.strip():
                    print_info(f"  {line.strip()}")
        print_success("Frontend built successfully")
        return True
    except subprocess.CalledProcessError as e:
        print_error(f"Frontend build failed: {e.stderr if e.stderr else str(e)}")
        return False


def install_pip_dependencies(project_root, dry_run=False):
    """Install pip dependencies in the backend virtual environment.

    Args:
        project_root: Path to project root
        dry_run: If True, only show what would be done

    Returns:
        bool: True if successful
    """
    backend_dir = project_root / 'backend'
    if not backend_dir.exists():
        print_warning("Backend directory not found - skipping pip install")
        return True

    requirements_txt = backend_dir / 'requirements.txt'
    if not requirements_txt.exists():
        print_warning("requirements.txt not found - skipping pip install")
        return True

    # Find the Python interpreter in venv
    venv_pip = backend_dir / 'venv' / 'bin' / 'pip'
    if not venv_pip.exists():
        print_error("Virtual environment not found. Run setup.py first.")
        return False

    if dry_run:
        print_info("DRY RUN: Would run 'pip install -r requirements.txt' in backend/")
        return True

    try:
        print_info("Running pip install -r requirements.txt...")
        result = run_command(
            f'{venv_pip} install -r requirements.txt',
            cwd=backend_dir,
            capture_output=True
        )
        if result.stdout:
            # Show relevant lines (filter out "Requirement already satisfied")
            lines = result.stdout.strip().split('\n')
            new_installs = [
                ln for ln in lines
                if 'Successfully installed' in ln or 'Installing' in ln
            ]
            if new_installs:
                for line in new_installs:
                    print_info(f"  {line.strip()}")
            else:
                print_info("  All requirements already satisfied")
        print_success("pip dependencies installed")
        return True
    except subprocess.CalledProcessError as e:
        print_error(f"pip install failed: {e.stderr if e.stderr else str(e)}")
        return False


def determine_services_to_restart(changed_files):
    """Determine which services need restart based on changed files.

    Args:
        changed_files: List of file paths that changed

    Returns:
        set: Set of service names that need restart ('backend', 'frontend')
    """
    services = set()

    # Root-level files that don't require restarts
    no_restart_files = {
        'update.py', 'setup.py', 'README.md', 'CLAUDE.md', 'LICENSE',
        '.gitignore', '.pre-commit-config.yaml', 'COMMERCIALIZATION.md',
    }

    for filepath in changed_files:
        # Normalize path separators
        filepath = filepath.replace('\\', '/')

        # Skip files that don't require restarts
        if filepath in no_restart_files:
            continue

        # Skip documentation and config files
        if filepath.endswith('.md') and not filepath.startswith('backend/'):
            continue

        # Backend files - Python code in backend/, requirements, migrations
        if (
            filepath.startswith('backend/') or
            filepath.startswith('migrations/') or
            'requirements' in filepath.lower()
        ):
            services.add('backend')

        # Frontend files - React/TypeScript code, package.json, etc.
        if (
            filepath.startswith('frontend/') or
            'package.json' in filepath or
            'package-lock.json' in filepath or
            'vite.config' in filepath or
            'tailwind.config' in filepath or
            'tsconfig' in filepath
        ):
            services.add('frontend')

        # .env files affect both services
        if '.env' in filepath and not filepath.endswith('.md'):
            services.add('backend')
            services.add('frontend')

        # Scripts in scripts/ folder don't need restarts
        if filepath.startswith('scripts/'):
            continue

        # Deployment configs don't need service restart (they're for deploying)
        if filepath.startswith('deployment/'):
            continue

    return services


# update.py always pulls the main line. A mistaken run on a production
# checkout (a release/v3.x branch or a detached tag, which is how prod
# deploys) would yank the wrong line into production, so refuse those.
RELEASE_LINE_BRANCHES = ('release/v3.x',)


def git_current_branch(project_root):
    """Current branch name, or None when HEAD is detached / unknown."""
    try:
        result = run_command(
            'git rev-parse --abbrev-ref HEAD', cwd=project_root, capture_output=True, quiet=True
        )
    except subprocess.CalledProcessError:
        return None
    branch = result.stdout.strip()
    return None if branch in ('', 'HEAD') else branch


def git_head_tag(project_root):
    """Release tag at HEAD, or None when HEAD is not exactly on a tag."""
    try:
        result = run_command(
            'git describe --tags --exact-match HEAD', cwd=project_root, capture_output=True, quiet=True
        )
    except subprocess.CalledProcessError:
        return None
    return result.stdout.strip() or None


def check_pull_allowed(project_root):
    """Guard: refuse to pull main into a release-line or tagged checkout.

    Returns (allowed, reason): allowed is False with a human-readable reason
    when this checkout looks like production (release branch or exact tag).
    """
    tag = git_head_tag(project_root)
    if tag:
        return False, (
            f"checkout is at release tag {tag} (how production deploys) — "
            "refusing 'git pull origin main'. Ship the tagged release "
            "procedure in docs/DEPLOYMENT.md instead."
        )
    branch = git_current_branch(project_root)
    if branch in RELEASE_LINE_BRANCHES:
        return False, (
            f"checkout is on release branch {branch} — refusing "
            "'git pull origin main'. Merge the release line forward instead."
        )
    return True, ""


def git_pull(project_root, dry_run=False):
    """Pull latest changes from git.

    Returns:
        tuple: (success, has_changes, services_to_restart, npm_changed, pip_changed)
    """
    print_step(1, "Pulling latest changes from git...")

    allowed, reason = check_pull_allowed(project_root)
    if not allowed:
        print_error(f"Git pull refused: {reason}")
        return False, False, set(), False, False

    if dry_run:
        print_info("DRY RUN: Would run 'git pull origin main'")
        return True, True, {'backend', 'frontend'}, True, True  # Assume all in dry run

    try:
        # First fetch to see what's available
        run_command('git fetch origin', cwd=project_root, capture_output=True)

        # Get the commit range before pulling
        current_head = run_command('git rev-parse HEAD', cwd=project_root, capture_output=True)
        current_hash = current_head.stdout.strip()

        # Pull the changes
        result = run_command('git pull origin main', cwd=project_root, capture_output=True)

        if 'Already up to date' in result.stdout:
            print_success("Already up to date - no changes pulled")
            return True, False, set(), False, False  # Success but no changes, no services to restart

        print_success("Successfully pulled latest changes")
        if result.stdout:
            # Show summary of changes
            lines = result.stdout.strip().split('\n')
            for line in lines[:10]:  # Show first 10 lines
                print_info(line)

        # Get list of changed files since previous HEAD
        diff_result = run_command(
            f'git diff --name-only {current_hash}..HEAD',
            cwd=project_root,
            capture_output=True
        )
        changed_files = [f.strip() for f in diff_result.stdout.strip().split('\n') if f.strip()]

        # Determine which services need restart
        services = determine_services_to_restart(changed_files)

        # Check if npm dependencies changed
        npm_changed = check_npm_changes(changed_files)

        # Check if pip dependencies changed
        pip_changed = check_pip_changes(changed_files)

        if services:
            print_info(f"Services requiring restart: {', '.join(sorted(services))}")
        else:
            print_info("No service restarts required (config/docs only)")

        if npm_changed:
            print_info("npm dependencies changed - will run npm install")

        if pip_changed:
            print_info("pip dependencies changed - will run pip install")

        return True, True, services, npm_changed, pip_changed

    except subprocess.CalledProcessError as e:
        print_error(f"Git pull failed: {e.stderr if e.stderr else str(e)}")
        return False, False, set(), False, False


def stop_services(os_type, project_root, dry_run=False, services_to_stop=None):
    """Stop the backend and/or frontend services.

    Args:
        os_type: Operating system type ('linux', 'mac', 'unknown')
        project_root: Path to project root
        dry_run: If True, only show what would be done
        services_to_stop: Set of services to stop ('backend', 'frontend').
                         If None, stops all services.
    """
    if services_to_stop is None:
        services_to_stop = {'backend', 'frontend'}

    if not services_to_stop:
        print_step(2, "No services require restart - skipping stop")
        return True

    print_step(2, f"Stopping services: {', '.join(sorted(services_to_stop))}...")

    all_commands = get_service_commands(os_type, project_root)
    if not all_commands:
        print_warning("Unknown OS - skipping service management")
        return True

    services_stopped = []

    for service_name in ['backend', 'frontend']:
        if service_name not in services_to_stop:
            continue

        commands = all_commands[service_name]

        # Check if service exists
        if not dry_run and not service_exists(commands, project_root):
            print_info(f"{service_name.capitalize()} service not installed - skipping")
            continue

        if dry_run:
            print_info(f"DRY RUN: Would stop {service_name} service")
            continue

        try:
            run_command(commands['stop'], cwd=project_root, check=False)
            print_success(f"{service_name.capitalize()} service stopped")
            services_stopped.append(service_name)
        except Exception as e:
            print_warning(f"Could not stop {service_name} service (may not be running): {e}")

    return True  # Continue even if services weren't running


def backup_database(project_root, dry_run=False):
    """Create a backup of the database."""
    print_step(3, "Backing up database...")

    try:
        db_config = get_database_config(project_root)
    except ValueError as exc:
        print_error(str(exc))
        return False

    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    backup_dir = project_root / 'backend' / 'backups'

    if db_config.backend == 'sqlite':
        db_path = db_config.sqlite_path
        if not db_path or not db_path.exists():
            print_error(f"Configured SQLite database not found: {db_path or '(unknown)'}")
            return False

        backup_path = backup_dir / f'{db_path.name}.bak.update_{timestamp}'

        if dry_run:
            print_info(f"DRY RUN: Would backup SQLite database {db_path} to {backup_path}")
            return True

        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(db_path, backup_path)
            print_success(f"SQLite database backed up to: backups/{backup_path.name}")
            return True
        except Exception as e:
            print_error(f"SQLite database backup failed: {e}")
            return False

    dump_url = postgres_dump_url(db_config.url)
    backup_path = backup_dir / f'postgres.bak.update_{timestamp}.dump'

    if dry_run:
        print_info(f"DRY RUN: Would run pg_dump -Fc to {backup_path}")
        return True

    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        safe_url, env = pg_dump_url_and_env(dump_url)
        env['PGCONNECT_TIMEOUT'] = os.environ.get('PGCONNECT_TIMEOUT', '10')
        run_command(
            f'pg_dump -Fc --dbname={shlex.quote(safe_url)} --file={shlex.quote(str(backup_path))}',
            cwd=project_root,
            capture_output=True,
            env=env,
        )
        print_success(f"PostgreSQL database backed up to: backups/{backup_path.name}")
        return True
    except Exception as e:
        print_error(f"PostgreSQL database backup failed: {e}")
        return False


def migration_supports_database(migration_path, db_backend):
    """Best-effort migration compatibility gate.

    SQLite can run all top-level migrations. PostgreSQL must not run legacy
    scripts that import sqlite3/aiosqlite directly; those can create or mutate
    backend/trading.db and leave the real PostgreSQL schema untouched.
    """
    if db_backend == 'sqlite':
        return True

    text = migration_path.read_text(encoding='utf-8')
    uses_db_utils = 'migrations.db_utils' in text or 'get_migration_connection' in text or 'is_postgres' in text
    imports_sqlite_directly = re.search(r'^\s*import\s+(sqlite3|aiosqlite)\b', text, re.MULTILINE)
    imports_sqlite_from = re.search(r'^\s*from\s+(sqlite3|aiosqlite)\b', text, re.MULTILINE)

    if uses_db_utils:
        return True
    return not (imports_sqlite_directly or imports_sqlite_from)


def select_migration_files(migrations_dir):
    """List all top-level migration files. Migrations must be idempotent (safe
    to run every time — see CLAUDE.md), so every update always runs the full
    compatible set rather than trying to infer which ones "changed": that
    inference is only as good as the git diff it's based on, and any gap in it
    permanently strands an install behind (a real one was found this way —
    see migration 098's fix)."""
    return sorted([
        f for f in migrations_dir.iterdir()
        if f.suffix == '.py' and f.name not in {'__init__.py', 'db_utils.py', '_runner.py'}
    ])


def _open_migration_ledger(project_root, db_config):
    """Open a sync DB connection and ensure system.schema_migrations exists."""
    backend_dir = project_root / 'backend'
    # Import helpers from backend/migrations without running a script
    sys.path.insert(0, str(backend_dir))
    try:
        from migrations.db_utils import (  # type: ignore
            ensure_schema_migrations_table,
            get_migration_connection,
            migration_ledger_has,
            migration_ledger_record,
        )
    except Exception as e:
        print_warning(f"Migration ledger unavailable ({e}); falling back to full re-run")
        return None, None, None, None

    # Ensure DATABASE_URL is visible to db_utils
    os.environ['DATABASE_URL'] = db_config.url
    try:
        conn = get_migration_connection()
        ensure_schema_migrations_table(conn)
        return conn, migration_ledger_has, migration_ledger_record, None
    except Exception as e:
        print_warning(f"Migration ledger open failed ({e}); falling back to full re-run")
        return None, None, None, None


def run_migrations(project_root, dry_run=False):
    """Run pending migrations (ledger-backed; idempotent scripts still safe)."""
    print_step(4, "Running migrations...")

    migrations_dir = project_root / 'backend' / 'migrations'
    if not migrations_dir.exists():
        print_warning("Migrations directory not found")
        return True

    db_config = validate_database_target(project_root)
    if db_config is None:
        return False

    # Find the Python interpreter in venv
    venv_python = project_root / 'backend' / 'venv' / 'bin' / 'python'
    if not venv_python.exists():
        print_error("Virtual environment not found. Run setup.py first.")
        return False

    migration_files = select_migration_files(migrations_dir)

    if not migration_files:
        print_info("No migration files found")
        return True

    print_info(f"Found {len(migration_files)} migration file(s)")

    backend_dir = project_root / 'backend'
    success_count = 0
    skip_count = 0

    # Newer migrations import the `migrations` package (e.g.
    # `from migrations.db_utils import ...`). Running a migration as a script
    # puts the migrations/ dir on sys.path, not backend/, so that import fails
    # unless backend/ is on PYTHONPATH. Inject it here.
    migration_env = {
        **os.environ,
        'PYTHONPATH': str(backend_dir),
        'DATABASE_URL': db_config.url,
    }

    ledger_conn = None
    ledger_has = None
    ledger_record = None
    if not dry_run:
        ledger_conn, ledger_has, ledger_record, _ = _open_migration_ledger(
            project_root, db_config,
        )
        if ledger_conn is not None:
            print_info("Using schema_migrations ledger (skip already-recorded files)")

    try:
        for migration in migration_files:
            migration_name = migration.name

            if not migration_supports_database(migration, db_config.backend):
                skip_count += 1
                print_warning(f"  {migration_name}: Skipped (not safe for {db_config.backend})")
                continue

            if dry_run:
                print_info(f"DRY RUN: Would run migration: {migration_name}")
                continue

            # Ledger short-circuit: never re-run a successfully recorded migration
            if ledger_has is not None and ledger_conn is not None:
                try:
                    if ledger_has(ledger_conn, migration_name):
                        skip_count += 1
                        print_info(f"  {migration_name}: Already applied (ledger)")
                        continue
                except Exception as e:
                    print_warning(f"  {migration_name}: ledger check failed ({e})")

            try:
                result = run_command(
                    f'{venv_python} migrations/_runner.py migrations/{migration_name}',
                    cwd=backend_dir,
                    capture_output=True,
                    env=migration_env
                )

                output = result.stdout.strip() if result.stdout else ''
                out_l = output.lower()

                already_markers = (
                    "already exists",
                    "already applied",
                    "already present",
                    "no-op",
                    "noop",
                    "nothing to do",
                    "nothing to change",
                    "0 columns added",
                    "skipping",
                    "skipped",
                    "no changes",
                )
                applied_markers = (
                    "completed successfully",
                    "migration completed",
                    "columns added",
                    "created table",
                    "created index",
                    "added column",
                )

                if not out_l or any(m in out_l for m in already_markers):
                    skip_count += 1
                    print_info(f"  {migration_name}: Already applied")
                elif any(m in out_l for m in applied_markers) and not any(
                    m in out_l for m in ("0 columns", "0 tables")
                ):
                    success_count += 1
                    print_success(f"  {migration_name}: Applied")
                    if output:
                        for line in output.split('\n')[:8]:
                            if line.strip():
                                print_info(f"    {line}")
                else:
                    success_count += 1
                    print_success(f"  {migration_name}: Completed")
                    if output:
                        for line in output.split('\n')[:8]:
                            if line.strip():
                                print_info(f"    {line}")

                # Record success whether first-time or idempotent no-op so the
                # next deploy skips this file entirely.
                if ledger_record is not None and ledger_conn is not None:
                    try:
                        ledger_record(ledger_conn, migration_name)
                    except Exception as e:
                        print_warning(
                            f"  {migration_name}: ledger record failed ({e})"
                        )

            except subprocess.CalledProcessError as e:
                print_error(f"  {migration_name}: Failed")
                if e.stderr:
                    print_error(f"    {e.stderr}")
                return False
    finally:
        if ledger_conn is not None:
            try:
                ledger_conn.close()
            except Exception:
                pass

    if not dry_run:
        print_success(
            f"Migrations complete: {success_count} applied, {skip_count} already done"
        )

    return True


def start_services(os_type, project_root, dry_run=False, services_to_start=None):
    """Start the backend and/or frontend services.

    Args:
        os_type: Operating system type ('linux', 'mac', 'unknown')
        project_root: Path to project root
        dry_run: If True, only show what would be done
        services_to_start: Set of services to start ('backend', 'frontend').
                          If None, starts all services.
    """
    if services_to_start is None:
        services_to_start = {'backend', 'frontend'}

    if not services_to_start:
        print_step(5, "No services require restart - skipping start")
        return True

    print_step(5, f"Starting services: {', '.join(sorted(services_to_start))}...")

    all_commands = get_service_commands(os_type, project_root)
    if not all_commands:
        print_warning("Unknown OS - skipping service management")
        return True

    all_started = True

    for service_name in ['backend', 'frontend']:
        if service_name not in services_to_start:
            continue

        commands = all_commands[service_name]

        # Check if service exists
        if not dry_run and not service_exists(commands, project_root):
            print_info(f"{service_name.capitalize()} service not installed - skipping")
            continue

        if dry_run:
            print_info(f"DRY RUN: Would start {service_name} service")
            continue

        try:
            run_command(commands['start'], cwd=project_root, check=False)
            print_success(f"{service_name.capitalize()} service started")

            # Show service status
            try:
                result = run_command(commands['status'], cwd=project_root, capture_output=True, check=False)
                if result.stdout:
                    # Show relevant status lines (just first 3 for brevity)
                    for line in result.stdout.split('\n')[:3]:
                        if line.strip():
                            print(f"    {line}")
            except Exception:
                pass

        except Exception as e:
            print_error(f"Could not start {service_name} service: {e}")
            all_started = False

    return all_started


def main():
    parser = argparse.ArgumentParser(
        description='Zenith Grid Update Script - Update and migrate the application',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 update.py                  # Full update with prompts
  python3 update.py --yes            # Auto-confirm all prompts
  python3 update.py --dry-run        # Preview changes without executing
  python3 update.py --no-backup      # Skip database backup
  python3 update.py --changelog      # Show last 5 versions' changes
  python3 update.py --changelog 10   # Show last 10 versions' changes
  python3 update.py --changelog v0.86.0  # Show what changed in v0.86.0
  python3 update.py --changelog 2026-03-28  # Show versions tagged since a date
        """
    )
    parser.add_argument('--yes', '-y', action='store_true',
                        help='Skip confirmation prompts')
    parser.add_argument('--no-backup', action='store_true',
                        help='Skip database backup (not recommended)')
    parser.add_argument('--dry-run', action='store_true',
                        help='Show what would be done without executing')
    parser.add_argument('--skip-pull', action='store_true',
                        help='Skip git pull (useful if already pulled manually)')
    parser.add_argument('--preview', '-p', action='store_true',
                        help='Preview incoming commits before pulling (then exit)')
    parser.add_argument('--diff', '-d', action='store_true',
                        help='With --preview, also show full file diffs')
    parser.add_argument('--changelog', '-c', nargs='?', const='5', default=None,
                        metavar='N|VERSION',
                        help='Show changelog: N versions (default 5) or specific version (e.g., v0.86.0)')
    parser.add_argument('--migrate-only', action='store_true',
                        help=(
                            'Only back up and run migrations — no git pull, no pip/npm install, '
                            'no service management. For deploy scripts (e.g. ship-lightsail.sh) that '
                            'already control the pull and the service stop/start themselves and just '
                            'need migrations applied against the already-updated checkout in between.'
                        ))

    args = parser.parse_args()

    # Determine project root (where this script is located)
    project_root = Path(__file__).parent.absolute()

    if args.migrate_only:
        print_header("Zenith Grid Migrations")
        if not args.no_backup and not backup_database(project_root, args.dry_run):
            print_error("Migration failed at database backup step")
            sys.exit(1)
        if not run_migrations(project_root, args.dry_run):
            print_error("Migration failed")
            sys.exit(1)
        print_success("Migrations complete")
        sys.exit(0)

    # Detect OS
    os_type = detect_os()

    # Handle --changelog mode (exit after showing changelog)
    if args.changelog is not None:
        show_changelog(project_root, args.changelog)
        sys.exit(0)

    # Handle --preview mode (exit after showing preview)
    if args.preview:
        has_changes = preview_incoming_changes(project_root, show_diff=args.diff)
        if has_changes:
            print_info("Run 'python3 update.py' to apply these changes")
        sys.exit(0)

    print_header("Zenith Grid Update")
    print_info(f"Project root: {project_root}")
    print_info(f"Operating System: {os_type}")

    if args.dry_run:
        print_warning("DRY RUN MODE - No changes will be made")

    # Confirmation prompt
    if not args.yes and not args.dry_run:
        print()
        print_warning("This will:")
        step = 1
        if not args.skip_pull:
            print(f"  {step}. Pull latest changes from git")
            step += 1
        else:
            print_info("  (Skipping git pull)")
        print(f"  {step}. Stop services (backend and frontend)")
        step += 1
        if not args.no_backup:
            print(f"  {step}. Backup the database")
            step += 1
        print(f"  {step}. Run all database migrations")
        step += 1
        print(f"  {step}. Restart services (backend and frontend)")
        print()

        response = input(f"{Colors.BOLD}Continue? [y/N]: {Colors.ENDC}").strip().lower()
        if response not in ('y', 'yes'):
            print_info("Update cancelled")
            sys.exit(0)

    print()

    # Step 1: Git pull (unless --skip-pull)
    services_to_restart = {'backend', 'frontend'}  # Default to both
    npm_changed = True  # Default to True if skipping pull
    pip_changed = True  # Default to True if skipping pull
    if args.skip_pull:
        print_step(1, "Skipping git pull (--skip-pull)")
        print_info("Assuming changes were already pulled manually - will restart all services")
        has_changes = True  # Assume there are changes to process
    else:
        success, has_changes, services_to_restart, npm_changed, pip_changed = git_pull(
            project_root,
            args.dry_run,
        )
        if not success:
            print_error("Update failed at git pull step")
            sys.exit(1)

        # If no changes were pulled, skip service restart
        if not has_changes and not args.dry_run:
            print()
            print_header("No Updates Available")
            print_success("Already running the latest version - services left running")
            sys.exit(0)

    # Step 2: Stop services (only those that need restart)
    if not stop_services(os_type, project_root, args.dry_run, services_to_restart):
        print_error("Update failed at stop services step")
        sys.exit(1)

    # Step 3: Backup database (only if backend is being restarted)
    if 'backend' in services_to_restart:
        if not args.no_backup:
            if not backup_database(project_root, args.dry_run):
                print_error("Update failed at database backup step")
                # Try to restart services before exiting
                start_services(os_type, project_root, args.dry_run, services_to_restart)
                sys.exit(1)
        else:
            print_step(3, "Skipping database backup (--no-backup)")
    else:
        print_step(3, "Skipping database backup (no backend changes)")

    # Step 4: Run migrations (only if backend is being restarted)
    if 'backend' in services_to_restart:
        if not run_migrations(project_root, args.dry_run):
            print_error("Update failed at migrations step")
            # Try to restart services before exiting
            start_services(os_type, project_root, args.dry_run, services_to_restart)
            sys.exit(1)
    else:
        print_step(4, "Skipping migrations (no backend changes)")

    # Step 4.5: Install pip dependencies (only if requirements.txt changed)
    if pip_changed and 'backend' in services_to_restart:
        print_step("4.5", "Installing pip dependencies...")
        if not install_pip_dependencies(project_root, args.dry_run):
            print_error("Update failed at pip install step")
            # Try to restart services before exiting
            start_services(os_type, project_root, args.dry_run, services_to_restart)
            sys.exit(1)
    elif 'backend' in services_to_restart:
        print_step("4.5", "Skipping pip install (no requirements changes)")

    # Step 4.6: Install npm dependencies (only if package.json/lock changed)
    if npm_changed and 'frontend' in services_to_restart:
        print_step("4.6", "Installing npm dependencies...")
        if not install_npm_dependencies(project_root, args.dry_run):
            print_error("Update failed at npm install step")
            # Try to restart services before exiting
            start_services(os_type, project_root, args.dry_run, services_to_restart)
            sys.exit(1)
    elif 'frontend' in services_to_restart:
        print_step("4.6", "Skipping npm install (no package changes)")

    # Step 4.7: Build frontend for production (always when frontend changes)
    if 'frontend' in services_to_restart:
        print_step("4.7", "Building frontend for production...")
        if not build_frontend(project_root, args.dry_run):
            print_error("Update failed at frontend build step")
            start_services(os_type, project_root, args.dry_run, services_to_restart)
            sys.exit(1)

    # Step 5: Start services (only those that need restart)
    if not start_services(os_type, project_root, args.dry_run, services_to_restart):
        print_error("Update failed at start services step")
        sys.exit(1)

    print()
    print_header("Update Complete!")

    if args.dry_run:
        print_info("This was a dry run - no changes were made")
    else:
        if services_to_restart:
            print_success(f"Restarted services: {', '.join(sorted(services_to_restart))}")
        else:
            print_success("No services required restart (config/docs only changes)")
        print_info("Check service status with:")
        if 'backend' in services_to_restart:
            print_info("  sudo systemctl status trading-bot-backend")
        if 'frontend' in services_to_restart:
            print_info("  sudo systemctl status trading-bot-frontend")


if __name__ == '__main__':
    main()
