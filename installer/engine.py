"""Installer engine: dependency manifest, update checks, uninstall.

Shared by the GUI wizard (installer/web_server.py) and the text wizard
(installer/tui.py). The engine only *describes* and *orchestrates* — every
step delegates to setup.py so there is exactly one implementation.
"""

import base64
import json
import os
import platform
import shutil
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
try:
    import setup
except ImportError:  # pragma: no cover - running outside the repo (tests stub it)
    setup = None


def _engine_version():
    try:
        from installer import _version as _v
        if getattr(_v, '__version__', None):
            return _v.__version__
    except Exception:
        pass
    return os.environ.get('INSTALLER_VERSION', 'dev')


INSTALLER_VERSION = _engine_version()
UPDATE_CHECK_URL = 'https://api.github.com/repos/lromero74/ZenithGrid/releases'
# Stable-channel pointer (same file the web update check reads): names the
# newest PROMOTED installer release. Releases above it may exist (assets
# staged, gates pending) but are not offered until the pointer advances.
# See docs/planning/update-hold/.
CHANNEL_CHECK_URL = ('https://api.github.com/repos/lromero74/ZenithGrid/contents/'
                     'deployment/release-channel.json?ref=main')
UPDATE_TIMEOUT_S = 10


def dependency_plan(project_root):
    """Ordered install plan. Each item: id, label, why, mandatory flag,
    and a live status string ('ready' | 'missing' | 'optional')."""
    is_binary = False
    try:
        from installer import web_server as _ws
        is_binary = _ws._zenithgrid_binary_path() is not None
    except Exception:
        pass
    sys_name = platform.system().lower()

    def _status(check_fn, *args):
        try:
            return 'ready' if check_fn(*args) else 'missing'
        except Exception:
            return 'missing'

    plan = []
    if not is_binary:
        plan.append({
            'id': 'python', 'label': 'Python 3.12 virtualenv + packages',
            'why': 'Runs the backend (FastAPI trading engine). Pins predate '
                   'Python 3.13, so the installer picks 3.12/3.11 explicitly.',
            'mandatory': True,
            'status': _status(setup.check_venv_exists, project_root),
        })
        plan.append({
            'id': 'node', 'label': 'Node.js + npm',
            'why': 'Builds the React frontend. Installed via Homebrew '
                   '(macOS) or your system package manager (Linux).',
            'mandatory': True,
            'status': _status(setup.check_npm_installed),
        })
        plan.append({
            'id': 'frontend', 'label': 'Frontend packages (npm install)',
            'why': 'The dashboard UI. Includes the shared-games library '
                   'from the public lromero74/SharedGames repo.',
            'mandatory': True,
            'status': _status(setup.check_node_modules_exists, project_root),
        })
    plan.append({
        'id': 'redis', 'label': 'Redis (running)',
        'why': 'Rate limits, WebSocket fan-out, and the trading-leader lease '
               'live here — the backend refuses to start without it.',
        'mandatory': True,
        'status': _status(setup.check_redis_running),
    })
    plan.append({
        'id': 'database', 'label': 'Database tables',
        'why': 'Every position, trade, bot, and report row lives here.',
        'mandatory': True,
        'status': _status(
            lambda: (project_root / 'backend' / 'trading.db').exists()),
    })
    plan.append({
        'id': 'envfile', 'label': '.env secrets',
        'why': 'JWT signing key and the database URL. Generated locally, '
               'never leaves your machine.',
        'mandatory': True,
        'status': _status(lambda: (project_root / 'backend' / '.env').exists()),
    })
    plan.append({
        'id': 'ai', 'label': 'System AI provider key',
        'why': 'Coin safety categorization (APPROVED … BLACKLISTED). '
               'Without it, bots can trade any coin unfiltered.',
        'mandatory': False,
        'status': 'optional',
    })
    plan.append({
        'id': 'coinbase', 'label': 'Coinbase API credentials',
        'why': 'Live trading. Skippable — add later in Settings; paper '
               'trading works without any exchange keys.',
        'mandatory': False,
        'status': 'optional',
    })
    autostart_label = {
        'darwin': 'Autostart (LaunchAgents)',
        'linux': 'Autostart (systemd units)',
        'windows': 'Autostart (Task Scheduler or Windows Service)',
    }.get(sys_name, 'Autostart')
    plan.append({
        'id': 'autostart', 'label': autostart_label,
        'why': 'Starts ZenithGrid on login/boot. Optional — `./bot.sh start` '
               'works fine without it.',
        'mandatory': False,
        'status': 'optional',
    })
    return plan


def _version_tuple(tag):
    """Numeric version tuple for an 'installer-v<d>.<d>...' tag, else None.
    Non-numeric or empty parts make the tag junk; junk is never offered."""
    if not isinstance(tag, str) or not tag.startswith('installer-v'):
        return None
    parts = tag[len('installer-v'):].split('.')
    if not parts or not all(p.isascii() and p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def _channel_installer_tag(do_open):
    """The exact promoted installer tag from the stable-channel pointer,
    or None when the pointer cannot be read or names no valid installer
    version (no cap — legacy behavior)."""
    try:
        req = urllib.request.Request(
            CHANNEL_CHECK_URL,
            headers={'Accept': 'application/vnd.github+json',
                     'User-Agent': 'zenithgrid-installer'},
        )
        payload = json.load(do_open(req))
        channel = json.loads(base64.b64decode(payload['content']))
        tag = channel.get('installer')
        return tag if _version_tuple(tag) is not None else None
    except Exception:
        return None


def check_for_update(current_version=INSTALLER_VERSION, opener=None):
    """Return {'version': tag, 'url': html_url} for the newest valid
    installer-v* GitHub release newer than current_version, else None.
    Versions compare as numeric tuples (0.10.0 > 0.9.0). Never raises:
    network failures mean 'unknown', not an error.

    Prerelease (and draft) releases are never offered. When the
    stable-channel pointer can be read, ONLY its exact promoted
    installer release is offered — an at-or-below cap would implicitly
    promote every release the pointer skipped over, including a
    deliberately held one. A readable pointer whose release is absent
    offers nothing; an unreadable pointer falls back to legacy
    behavior (the installer's checks are one-shot and stateless, and
    held installer builds are drafts, which are never listed here —
    see docs/planning/update-hold/)."""
    try:
        do_open = opener or (lambda req: urllib.request.urlopen(req, timeout=UPDATE_TIMEOUT_S))
        req = urllib.request.Request(
            UPDATE_CHECK_URL,
            headers={'Accept': 'application/vnd.github+json',
                     'User-Agent': 'zenithgrid-installer'},
        )
        releases = json.load(do_open(req))
        cands = [r for r in releases
                 if _version_tuple(r.get('tag_name')) is not None
                 and not r.get('prerelease') and not r.get('draft')]
        promoted = _channel_installer_tag(do_open)
        if promoted is not None:
            cands = [r for r in cands if r.get('tag_name') == promoted]
        if not cands:
            return None
        if current_version == 'dev':
            cands.sort(key=lambda r: r.get('published_at', ''))
            newest = cands[-1]
        else:
            current = _version_tuple(current_version)
            if current is None:
                return None
            newer = [r for r in cands if _version_tuple(r['tag_name']) > current]
            if not newer:
                return None
            newest = max(newer, key=lambda r: _version_tuple(r['tag_name']))
        tag = newest['tag_name']
        return {'version': tag, 'url': newest.get('html_url', '')}
    except Exception:
        return None


def uninstall_plan(project_root):
    """List what `uninstall` would remove. Nothing is deleted here."""
    items = [
        ('venv', [str(project_root / 'backend' / 'venv')]),
        ('node_modules', [str(project_root / 'frontend' / 'node_modules')]),
        ('launchd_agents', [str(project_root / 'deployment' /
                                f'com.zenithgrid.{s}.plist') for s in ('backend', 'frontend')]),
        ('systemd_units', [str(project_root / 'deployment' /
                               f'zenith-{s}.service') for s in ('backend', 'frontend')]),
        ('windows_tasks', list(setup.WINDOWS_TASK_NAMES.values()) if setup else []),
        ('windows_services', list(setup.WINDOWS_SERVICE_NAMES.values()) if setup else []),
        ('database', [str(project_root / 'backend' / 'trading.db')]),
        ('env_file', [str(project_root / 'backend' / '.env')]),
    ]
    return [{'id': i, 'paths': p} for i, p in items]


def _unique_backup_path(dest_dir, name):
    """A backup path that never overwrites an earlier one: timestamped, with a
    counter if two uninstalls land in the same microsecond."""
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    base = os.path.join(dest_dir, f'{name}.pre-uninstall-{stamp}')
    path, n = base, 1
    while os.path.exists(path):
        path = f'{base}-{n}'
        n += 1
    return path


def uninstall(project_root, remove_data=False, backup_dir=None):
    """Remove installed services, venv, and node_modules. Database and .env
    are removed ONLY when remove_data=True, and trading.db is always backed
    up first. Refuses paths escaping project_root. Returns (ok, messages)."""
    messages = []
    failed = False

    def _inside(p):
        try:
            return os.path.realpath(p).startswith(os.path.realpath(str(project_root)) + os.sep)
        except Exception:
            return False

    root = str(project_root)
    # 1. Stop + remove services first so nothing holds files open.
    try:
        for svc in ('backend', 'frontend'):
            setup.service_action(project_root, svc, 'stop')
        system = platform.system().lower()
        if system == 'darwin':
            for label in ('com.zenithgrid.backend', 'com.zenithgrid.frontend'):
                p = os.path.expanduser(f'~/Library/LaunchAgents/{label}.plist')
                if os.path.isfile(p):
                    os.remove(p)
                    messages.append(f'removed LaunchAgent {label}')
        elif system == 'linux':
            for unit in ('zenith-backend', 'zenith-frontend'):
                setup._svc_run(['sudo', 'systemctl', 'disable', '--now', unit])
            messages.append('systemd units disabled')
        elif system == 'windows':
            setup.delete_windows_tasks()
            setup.delete_windows_services()
            messages.append('windows tasks and services removed')
    except Exception as e:  # noqa: BLE001
        failed = True
        messages.append(f'service teardown had issues (continuing): {e}')

    # 2. Generated install outputs (never user data).
    for rel in (os.path.join('backend', 'venv'),
                os.path.join('frontend', 'node_modules')):
        p = os.path.join(root, rel)
        if _inside(p) and os.path.isdir(p):
            shutil.rmtree(p, ignore_errors=True)
            if os.path.exists(p):
                failed = True
                messages.append(f'could not remove {rel}')
            else:
                messages.append(f'removed {rel}')

    # 3. Deployment manifests this install generated.
    for fname in ('com.zenithgrid.backend.plist', 'com.zenithgrid.frontend.plist',
                  'zenith-backend.service', 'zenith-frontend.service',
                  'com.zenithgrid.db-cleanup.plist', 'zenithgrid-db-cleanup.service',
                  'zenith-db-cleanup.timer', 'zenithgrid_service.py'):
        p = os.path.join(root, 'deployment', fname)
        if _inside(p) and os.path.isfile(p):
            try:
                os.remove(p)
                messages.append(f'removed deployment/{fname}')
            except OSError as e:
                failed = True
                messages.append(f'could not remove deployment/{fname}: {e}')

    # 4. User data — only with explicit consent, always backed up first.
    if remove_data:
        dest_dir = backup_dir or os.path.join(root, 'backups')
        db = os.path.join(root, 'backend', 'trading.db')
        if os.path.isfile(db):
            os.makedirs(dest_dir, exist_ok=True)
            backup = _unique_backup_path(dest_dir, 'trading.db')
            shutil.copy2(db, backup)
            messages.append(f'database backed up to {backup}')
            try:
                os.remove(db)
                messages.append('database removed')
            except OSError as e:
                failed = True
                messages.append(f'could not remove database: {e}')
        # .env holds the key for stored exchange credentials: back it up first,
        # and never delete it unless the backup exists.
        envf = os.path.join(root, 'backend', '.env')
        if os.path.isfile(envf) and _inside(envf):
            os.makedirs(dest_dir, exist_ok=True)
            env_backup = _unique_backup_path(dest_dir, '.env')
            try:
                shutil.copy2(envf, env_backup)
                os.chmod(env_backup, 0o600)
                messages.append(f'.env backed up to {env_backup}')
            except OSError as e:
                failed = True
                messages.append(f'could not back up .env, left in place: {e}')
            else:
                try:
                    os.remove(envf)
                    messages.append('.env removed')
                except OSError as e:
                    failed = True
                    messages.append(f'could not remove .env: {e}')
    else:
        messages.append('kept user data (trading.db, .env) — re-run with data removal to delete them')

    return (not failed), messages
