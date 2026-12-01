"""Text-mode installer wizard (no browser needed).

`python3 -m installer.tui` (or the compiled installer binary with `--tui`).
Mirrors the GUI wizard step for step through the shared engine + setup.py —
same checks, same installers, same admin/coinbase flow.
"""

import getpass
import os
import platform
import sys

sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parent.parent))

import setup  # noqa: E402
from installer import engine  # noqa: E402

PROJECT_ROOT = __import__('pathlib').Path(setup.get_project_root())


def _say(msg=''):
    print(msg, flush=True)


def _bar(label, done=True):
    mark = '[x]' if done else '[ ]'
    print(f'  {mark} {label}', flush=True)


def _choose_plan(plan):
    """Show the install plan; mandatory items are locked, optional items
    can be toggled. Returns the set of skipped optional ids."""
    print('\n== Install plan ==')
    print('Locked items are required and cannot be skipped.\n')
    skipped = set()
    optionals = [p for p in plan if not p['mandatory']]
    for p in plan:
        tag = 'LOCKED (required)' if p['mandatory'] else 'optional'
        state = p.get('status', '')
        print(f"  [{'#' if p['mandatory'] else ' '}] {p['label']}  [{tag}]  ({state})")
        print(f"      why: {p['why']}")
    for p in optionals:
        if p['id'] in ('ai', 'coinbase'):
            # Collected later as credentials, not installed now.
            continue
        ans = input(f"Include '{p['label']}'? [Y/n]: ").strip().lower()
        if ans in ('n', 'no'):
            skipped.add(p['id'])
    return skipped


def _install_missing(plan, skipped):
    import subprocess
    if 'python' not in skipped and any(p['id'] == 'python' and p['status'] != 'ready' for p in plan):
        print('\n-- Python packages --')
        if not setup.check_venv_exists(PROJECT_ROOT):
            if not setup.create_venv(PROJECT_ROOT):
                raise RuntimeError('could not create virtualenv')
        missing = setup.get_missing_packages(PROJECT_ROOT)
        if missing and not setup.install_dependencies(PROJECT_ROOT):
            raise RuntimeError('could not install Python packages')
        print('  done.')
    if 'node' not in skipped and any(p['id'] == 'node' and p['status'] != 'ready' for p in plan):
        print('\n-- Node.js --')
        system = platform.system().lower()
        if system == 'darwin':
            brew = setup.get_brew_path()
            if not brew:
                raise RuntimeError('Homebrew is required on macOS: https://brew.sh')
            r = subprocess.run([brew, 'install', 'node'])
            if r.returncode != 0 or not setup.check_npm_installed():
                raise RuntimeError('Node.js install failed')
        elif system == 'linux':
            raise RuntimeError('Install Node.js with your package manager first (nodejs + npm), then re-run.')
        else:
            raise RuntimeError(
                'Node.js auto-install is not supported on this OS — '
                'install it from https://nodejs.org, then re-run.')
        print('  done.')
    if 'frontend' not in skipped and any(p['id'] == 'frontend' and p['status'] != 'ready' for p in plan):
        print('\n-- Frontend packages (takes a few minutes) --')
        if not setup.install_frontend_dependencies(PROJECT_ROOT):
            raise RuntimeError('frontend install failed; re-run to retry')
        print('  done.')
    if 'redis' not in skipped:
        print('\n-- Redis --')
        if not setup.ensure_redis_available():
            raise RuntimeError('Redis is required and could not be started')
        print('  done.')


def _prompt(text, default=None, secret=False):
    if default:
        text = f'{text} [{default}]: '
    else:
        text = f'{text}: '
    if secret:
        try:
            val = getpass.getpass(text).strip()
        except Exception:
            val = input(text).strip()
    else:
        val = input(text).strip()
    return val or (default or '')


def _configure(skipped):
    print('\n== Database ==')
    backend = 'sqlite'
    ans = input('Database backend — sqlite (default) or postgres? [sqlite]: ').strip().lower()
    database_url = 'sqlite+aiosqlite:///./trading.db'
    if ans == 'postgres':
        backend = 'postgres'
        host = _prompt('Postgres host', 'localhost')
        port = _prompt('Postgres port', '5432')
        dbname = _prompt('Database name', 'zenithgrid')
        user = _prompt('Username', 'zenithgrid_app')
        pw = _prompt('Password', secret=True)
        database_url = f'postgresql+asyncpg://{user}:{pw}@{host}:{port}/{dbname}'

    config = {'db_backend': backend, 'database_url': database_url}
    include_ai = 'ai' not in skipped and setup.prompt_yes_no(
        'Configure a system AI key for coin safety categorization?', default='no')
    if include_ai:
        key = _prompt('AI API key (Anthropic/Claude recommended)', secret=True)
        if key:
            config['anthropic_api_key'] = key
    include_cb = 'coinbase' not in skipped and setup.prompt_yes_no(
        'Add Coinbase API credentials now? (else paper-trade first)', default='no')
    cb_name = cb_key = ''
    if include_cb:
        cb_name = _prompt('Coinbase CDP API key name')
        cb_key_path = _prompt('Path to .pem private key file')
        if cb_key_path:
            try:
                with open(os.path.expanduser(cb_key_path)) as f:
                    cb_key = f.read().strip()
            except OSError as e:
                print(f'  could not read key file: {e}')

    print('\nWriting .env + initializing database...')
    if not setup.generate_env_file(PROJECT_ROOT, config):
        raise RuntimeError('.env generation failed')
    if not setup.initialize_database(
            PROJECT_ROOT, {'db_backend': backend,
                           'database_url': config['database_url']}):
        raise RuntimeError('database initialization failed')

    print('\n== Admin user ==')
    while True:
        email = _prompt('Admin email')
        if '@' in email:
            break
        print('  that does not look like an email address.')
    while True:
        pw = _prompt('Admin password (min 8 chars)', secret=True)
        if len(pw) >= 8:
            break
        print('  too short.')
    name = _prompt('Display name (optional)')
    uid = setup.create_admin_user(PROJECT_ROOT, email, pw, name or None)
    if not uid:
        raise RuntimeError('admin creation failed')
    setup.seed_rbac_defaults(PROJECT_ROOT, uid)
    setup.seed_coin_categorizations(PROJECT_ROOT, uid)
    setup.create_paper_trading_account(PROJECT_ROOT, uid)
    if cb_name and cb_key:
        setup.create_coinbase_account(PROJECT_ROOT, uid, cb_name, cb_key)
        print('  Coinbase account added.')
    return uid


def _services(skipped):
    if 'autostart' in skipped:
        print('\nSkipping autostart (run ./bot.sh start to launch manually).')
        return
    system = platform.system().lower()
    print('\n== Autostart ==')
    if system == 'darwin':
        if setup.prompt_yes_no('Install LaunchAgents (auto-start on login)?', default='no'):
            user = os.getenv('USER', 'user')
            if setup.create_launchd_plist(PROJECT_ROOT, user):
                setup.install_launchd_services(PROJECT_ROOT, load_now=True)
    elif system == 'linux':
        if setup.prompt_yes_no('Create systemd units (needs sudo to enable)?', default='no'):
            user = os.getenv('USER', 'user')
            setup.create_systemd_service(PROJECT_ROOT, user)
            print('  Enable with: sudo systemctl enable --now zenith-backend zenith-frontend')
    elif system == 'windows':
        print('  1) Task Scheduler (runs at logon, no admin needed) [recommended]')
        print('  2) Windows Service (runs without login, needs an admin shell)')
        print('  3) Neither')
        choice = input('Choose [1/2/3, default 3]: ').strip() or '3'
        if choice == '1':
            setup.create_windows_task_scheduler(PROJECT_ROOT)
        elif choice == '2':
            setup.create_windows_service(PROJECT_ROOT)
    else:
        print(f'  Autostart is not supported on {system}; use ./bot.sh start.')


def _update_notice():
    info = engine.check_for_update()
    if info:
        print(f"\n*** Update available: {info['version']} — {info['url']}")


def _uninstall_flow():
    from installer import engine as _e
    print('ZenithGrid uninstall\n')
    plan = _e.uninstall_plan(PROJECT_ROOT)
    print('This will remove:')
    for item in plan:
        for p in item['paths']:
            print(f'  - {p}')
    print()
    ans = input('Proceed? This stops services and deletes the items above [y/N]: ').strip().lower()
    if ans not in ('y', 'yes'):
        print('Cancelled — nothing was removed.')
        return 1
    data = input('Also delete my data (trading.db + .env, backed up first)? [y/N]: ').strip().lower()
    ok, messages = _e.uninstall(PROJECT_ROOT, remove_data=data in ('y', 'yes'))
    for m in messages:
        print(f'  - {m}')
    return 0 if ok else 1


def main(argv=None):
    args = list(argv if argv is not None else sys.argv[1:])
    if '--uninstall' in args:
        return _uninstall_flow()
    print('ZenithGrid text installer\n')
    _update_notice()
    plan = engine.dependency_plan(PROJECT_ROOT)
    skipped = _choose_plan(plan)
    try:
        _install_missing(plan, skipped)
    except RuntimeError as e:
        print(f'\nFAILED: {e}\nFix it and re-run — completed steps are detected and skipped.')
        return 1
    try:
        _configure(skipped)
    except RuntimeError as e:
        print(f'\nFAILED: {e}')
        return 1
    _services(skipped)
    print('\nDone. Start with: ./bot.sh start   (then open http://localhost:5173)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
