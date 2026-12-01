#!/usr/bin/env python3
"""
Zenith Grid Setup Wizard
========================

Interactive setup script for initial application configuration.
Handles:
- OS detection (Linux/Mac)
- Python venv creation and dependency installation
- Frontend npm dependency installation
- Database initialization and migrations
- .env configuration with API keys
- Initial admin user creation
- Optional service installation (systemd/launchd)
- Auto-start services and display access URL

Usage:
  python3 setup.py                      # Full setup wizard
  python3 setup.py --services-only      # Only create/install service files
  python3 setup.py --uninstall-services # Stop and remove service files
  python3 setup.py --cleanup            # Remove dependencies (venv, node_modules, optionally db)
  python3 setup.py --help               # Show help
"""

import argparse
import base64
import getpass
import itertools
import os
import platform
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path


def _utcnow_sql() -> str:
    """Current UTC time as the string SQLAlchemy stores in SQLite DATETIME columns.

    Passing a str (not datetime) also avoids sqlite3's deprecated default
    datetime adapter (Python 3.12+).
    """
    return (
        datetime.now(timezone.utc)
        .replace(tzinfo=None)
        .isoformat(sep=" ", timespec="microseconds")
    )


# Required Python packages (mapped to import names where different)
REQUIRED_PACKAGES = {
    'fastapi': 'fastapi',
    'uvicorn': 'uvicorn',
    'websockets': 'websockets',
    'sqlalchemy': 'sqlalchemy',
    'aiosqlite': 'aiosqlite',
    'greenlet': 'greenlet',
    'pydantic': 'pydantic',
    'pydantic-settings': 'pydantic_settings',
    'email-validator': 'email_validator',
    'python-dotenv': 'dotenv',
    'httpx': 'httpx',
    'numpy': 'numpy',
    'PyJWT': 'jwt',
    'bcrypt': 'bcrypt',
    'anthropic': 'anthropic',
    'google-genai': 'google.genai',
    'openai': 'openai',
    'web3': 'web3',
    'eth-account': 'eth_account',
    'aiohttp': 'aiohttp',
    'feedparser': 'feedparser',
    'trafilatura': 'trafilatura',
    'Pillow': 'PIL',
    'pyotp': 'pyotp',
    'qrcode': 'qrcode',
}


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
    print(f"{Colors.GREEN}✓ {text}{Colors.ENDC}")


def print_warning(text):
    print(f"{Colors.YELLOW}⚠ {text}{Colors.ENDC}")


def print_error(text):
    print(f"{Colors.RED}✗ {text}{Colors.ENDC}")


def print_info(text):
    print(f"{Colors.BLUE}ℹ {text}{Colors.ENDC}")


class Spinner:
    """Animated spinner for long-running operations"""

    def __init__(self, message="Working"):
        self.message = message
        self.running = False
        self.thread = None
        self.spinner_chars = itertools.cycle(['⠋', '⠙', '⠹', '⠸', '⠼', '⠴', '⠦', '⠧', '⠇', '⠏'])

    def _spin(self):
        while self.running:
            char = next(self.spinner_chars)
            sys.stdout.write(f"\r{Colors.CYAN}{char} {self.message}...{Colors.ENDC}")
            sys.stdout.flush()
            time.sleep(0.1)

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._spin)
        self.thread.start()

    def stop(self, success=True, message=None):
        self.running = False
        if self.thread:
            self.thread.join()
        # Clear the spinner line
        sys.stdout.write('\r' + ' ' * (len(self.message) + 10) + '\r')
        sys.stdout.flush()
        # Print final status
        if message:
            if success:
                print_success(message)
            else:
                print_error(message)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.stop(success=(exc_type is None))
        return False


def run_with_spinner(command, message, success_msg=None, error_msg=None, **kwargs):
    """Run a subprocess command with a spinner animation"""
    spinner = Spinner(message)
    spinner.start()
    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            **kwargs
        )
        spinner.stop(
            success=(result.returncode == 0),
            message=success_msg if result.returncode == 0 else (error_msg or f"Failed: {result.stderr[:100]}")
        )
        return result
    except Exception as e:
        spinner.stop(success=False, message=error_msg or str(e))
        raise


def reexec_with_python311():
    """Re-execute this script with Python 3.11"""
    python311_path = shutil.which('python3.11')
    if python311_path:
        print()
        print_info("Restarting setup with Python 3.11...")
        print()
        # Re-exec with new Python, preserving any arguments
        os.execv(python311_path, [python311_path, __file__] + sys.argv[1:])
    else:
        print_error("Could not find python3.11 in PATH after installation")
        print_info("Please re-run setup manually with: python3.11 setup.py")


def get_project_root():
    """Get the project root directory"""
    return Path(__file__).parent.resolve()


def detect_os():
    """Detect operating system"""
    system = platform.system().lower()
    if system == 'darwin':
        return 'mac'
    elif system == 'linux':
        return 'linux'
    else:
        return 'unknown'


def get_homebrew_prefix():
    """
    Get Homebrew installation prefix based on architecture.

    Returns:
        str: Homebrew prefix path (/opt/homebrew for Apple Silicon, /usr/local for Intel)
    """
    machine = platform.machine()

    if machine == 'arm64':
        # Apple Silicon (M1, M2, M3, etc.)
        return '/opt/homebrew'
    else:
        # Intel Mac
        return '/usr/local'


def get_brew_path():
    """
    Get full path to brew executable.

    Returns:
        str: Full path to brew, or None if not found
    """
    # First try to find in PATH
    brew_in_path = shutil.which('brew')
    if brew_in_path:
        return brew_in_path

    # Try architecture-specific paths
    prefix = get_homebrew_prefix()
    brew_path = f'{prefix}/bin/brew'

    if os.path.exists(brew_path):
        return brew_path

    return None


def check_xcode_tools():
    """
    Check if Xcode Command Line Tools are installed (required for Homebrew on macOS).

    Returns:
        bool: True if installed, False otherwise
    """
    try:
        result = subprocess.run(
            ['xcode-select', '-p'],
            capture_output=True,
            check=False
        )
        return result.returncode == 0
    except FileNotFoundError:
        return False


def install_xcode_tools():
    """Prompt user to install Xcode Command Line Tools"""
    print_warning("Xcode Command Line Tools not found (required for Homebrew)")
    print()
    if prompt_yes_no("Install Xcode Command Line Tools?", default='yes'):
        print_info("Opening Xcode Command Line Tools installer...")
        print_info("After installation completes, please re-run: python3 setup.py")
        try:
            subprocess.run(['xcode-select', '--install'], check=False)
            sys.exit(0)
        except Exception as e:
            print_error(f"Failed to launch installer: {e}")
            return False
    else:
        print_info("Xcode Command Line Tools required for Homebrew.")
        print_info("Install manually: xcode-select --install")
        return False


def update_shell_path_for_homebrew():
    """
    Update PATH to include Homebrew after fresh installation.
    This allows subsequent commands to find brew without restarting shell.
    """
    prefix = get_homebrew_prefix()
    brew_bin = f'{prefix}/bin'

    # Add to current process PATH
    current_path = os.environ.get('PATH', '')
    if brew_bin not in current_path:
        os.environ['PATH'] = f'{brew_bin}:{current_path}'
        print_info(f"Added {brew_bin} to PATH for this session")


def prompt_yes_no(question, default='yes'):
    """Ask a yes/no question"""
    valid = {'yes': True, 'y': True, 'no': False, 'n': False}
    if default == 'yes':
        prompt = '[Y/n]'
    else:
        prompt = '[y/N]'

    while True:
        choice = input(f"{question} {prompt}: ").strip().lower()
        if choice == '':
            return valid[default]
        elif choice in valid:
            return valid[choice]
        else:
            print("Please respond with 'yes' or 'no' (or 'y' or 'n').")


def prompt_for_database_backend():
    """Prompt user to select database backend (SQLite or PostgreSQL).

    Returns:
        dict: {'db_backend': 'sqlite'|'postgres', 'database_url': str}
    """
    print()
    print_info("Database Backend Selection")
    print_info("  [1] SQLite (default — single-file, no setup needed)")
    print_info("  [2] PostgreSQL (recommended for production — concurrent writes)")
    print()

    while True:
        choice = input("Select database backend [1]: ").strip()
        if choice in ('', '1'):
            return {
                'db_backend': 'sqlite',
                'database_url': 'sqlite+aiosqlite:///./trading.db',
            }
        elif choice == '2':
            print()
            print_info("PostgreSQL connection details:")
            host = input("  Host [localhost]: ").strip() or "localhost"
            port = input("  Port [5432]: ").strip() or "5432"
            dbname = input("  Database name [zenithgrid]: ").strip() or "zenithgrid"
            user = input("  Username [zenithgrid_app]: ").strip() or "zenithgrid_app"
            password = getpass.getpass("  Password: ")
            if not password:
                print_error("Password cannot be empty.")
                continue
            url = f"postgresql+asyncpg://{user}:{password}@{host}:{port}/{dbname}"
            return {
                'db_backend': 'postgres',
                'database_url': url,
            }
        else:
            print("Please enter 1 or 2.")


def idempotent_insert(cursor, table, columns, values, unique_columns, is_postgres=False):
    """Insert a row if it doesn't already exist (works for SQLite and PostgreSQL).

    Args:
        cursor: Database cursor
        table: Table name
        columns: List of column names
        values: Tuple of values matching columns
        unique_columns: List of column names forming the uniqueness constraint
        is_postgres: True for PostgreSQL, False for SQLite
    """
    if is_postgres:
        col_list = ", ".join(columns)
        placeholders = ", ".join(["%s"] * len(values))
        conflict_cols = ", ".join(unique_columns)
        sql = f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) ON CONFLICT ({conflict_cols}) DO NOTHING"
        cursor.execute(sql, values)
    else:
        col_list = ", ".join(columns)
        placeholders = ", ".join(["?"] * len(values))
        sql = f"INSERT OR IGNORE INTO {table} ({col_list}) VALUES ({placeholders})"
        cursor.execute(sql, values)


def display_license_and_get_acceptance(project_root):
    """Display the license file and require user to accept it before proceeding"""
    license_path = project_root / 'LICENSE'

    if not license_path.exists():
        print_error("LICENSE file not found in project root!")
        print_info("Cannot proceed without license file.")
        return False

    print_header("License Agreement")
    print()

    # Read and display the license
    try:
        with open(license_path, 'r') as f:
            license_text = f.read()
    except Exception as e:
        print_error(f"Failed to read LICENSE file: {e}")
        return False

    # Display the license with a border
    print(f"{Colors.CYAN}{'─' * 60}{Colors.ENDC}")
    print()
    for line in license_text.strip().split('\n'):
        print(f"  {line}")
    print()
    print(f"{Colors.CYAN}{'─' * 60}{Colors.ENDC}")
    print()

    print_warning("IMPORTANT: You must read and agree to the license above before using this software.")
    print()

    # Require explicit "I AGREE" instead of just yes/no
    while True:
        prompt_msg = (
            f"{Colors.BOLD}Type 'I AGREE' to accept the license "
            f"terms (or 'quit' to exit): {Colors.ENDC}"
        )
        response = input(prompt_msg).strip()
        if response.upper() == 'I AGREE':
            print()
            print_success("License accepted. Proceeding with setup...")
            return True
        elif response.lower() in ('quit', 'exit', 'q'):
            print()
            print_info("Setup cancelled. You must accept the license to use this software.")
            return False
        else:
            print_warning("Please type 'I AGREE' exactly to accept, or 'quit' to exit.")


def prompt_input(question, default=None, required=True, password=False):
    """Prompt for user input"""
    if default:
        prompt = f"{question} [{default}]: "
    else:
        prompt = f"{question}: "

    while True:
        if password:
            value = getpass.getpass(prompt)
        else:
            value = input(prompt).strip()

        if not value and default:
            return default
        elif not value and required:
            print("This field is required.")
        else:
            return value


def validate_email(email):
    """Validate email format"""
    pattern = r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$'
    return re.match(pattern, email) is not None


def validate_password(password):
    """Validate password meets requirements"""
    if len(password) < 8:
        return False, "Password must be at least 8 characters"
    return True, ""


# AI Provider configuration with API key URLs
AI_PROVIDERS = {
    '1': {
        'name': 'Gemini (Google) - free tier available',
        'key': 'gemini',
        'env_key': 'gemini_api_key',
        'url': 'https://aistudio.google.com/apikey',
    },
    '2': {
        'name': 'Claude (Anthropic)',
        'key': 'claude',
        'env_key': 'anthropic_api_key',
        'url': 'https://console.anthropic.com/settings/keys',
    },
    '3': {
        'name': 'ChatGPT (OpenAI)',
        'key': 'openai',
        'env_key': 'openai_api_key',
        'url': 'https://platform.openai.com/api-keys',
    },
    '4': {
        'name': 'Grok (xAI)',
        'key': 'grok',
        'env_key': 'grok_api_key',
        'url': 'https://console.x.ai/',
    },
}


def prompt_for_ai_provider(config, existing_env=None):
    """Prompt user to select an AI provider and enter their API key

    Args:
        config: Configuration dict to update
        existing_env: Optional dict of existing .env values
    """
    if existing_env is None:
        existing_env = {}

    print()
    print_header("Select AI Provider")

    # Check if there's an existing provider configured
    existing_provider = existing_env.get('SYSTEM_AI_PROVIDER', '').lower()
    existing_provider_name = None
    default_choice = '1'

    if existing_provider:
        for num, provider in AI_PROVIDERS.items():
            if provider['key'] == existing_provider:
                existing_provider_name = provider['name']
                default_choice = num
                break

    if existing_provider_name:
        print_info(f"Currently configured: {existing_provider_name}")
    print()

    for num, provider in AI_PROVIDERS.items():
        marker = " (current)" if provider['key'] == existing_provider else ""
        print(f"  {num}. {provider['name']}{marker}")
    print()

    while True:
        choice = input(f"Enter choice [{default_choice}]: ").strip() or default_choice
        if choice in AI_PROVIDERS:
            break
        print_warning("Please enter 1, 2, 3, or 4")

    provider = AI_PROVIDERS[choice]
    print()
    print_info(f"Selected: {provider['name']}")
    print_info(f"Get your API key at: {provider['url']}")
    print()

    # Check for existing API key
    existing_key = existing_env.get(provider['env_key'], '')
    if existing_key:
        masked_key = existing_key[:8] + '...' + existing_key[-4:] if len(existing_key) > 12 else '***'
        print_info(f"Existing key found: {masked_key}")
        if prompt_yes_no("Keep existing API key?", default='yes'):
            api_key = existing_key
        else:
            api_key = prompt_input(f"New {provider['name']} API key", required=False)
    else:
        api_key = prompt_input(f"{provider['name']} API key", required=False)

    if api_key:
        config['system_ai_provider'] = provider['key']
        config[provider['env_key']] = api_key
        if existing_key and api_key == existing_key:
            print_success(f"Keeping existing {provider['name']} configuration")
        else:
            print_success(f"Configured {provider['name']} as system AI provider")
    else:
        print_warning("No API key provided, skipping AI configuration")

    return config


def check_python_version():
    """Ensure Python 3.10+ is being used (required for numpy 2.x, pandas 2.x)"""
    version = sys.version_info
    if version.major < 3 or (version.major == 3 and version.minor < 10):
        print_error(f"Python 3.10+ required. You have Python {version.major}.{version.minor}")

        os_type = detect_os()

        # Check if Python 3.11 is already installed
        python311_path = shutil.which('python3.11')
        if python311_path:
            print_info(f"Python 3.11 found at: {python311_path}")
            reexec_with_python311()
            return False  # Only reached if reexec fails

        # Offer to install Python 3.11
        if os_type == 'mac':
            # Check for Xcode Command Line Tools first (required for Homebrew)
            if not check_xcode_tools():
                if not install_xcode_tools():
                    sys.exit(1)
                # If we get here, user declined - can't proceed
                sys.exit(1)

            # Check if brew is available
            brew_path = get_brew_path()
            if brew_path:
                print()
                if prompt_yes_no("Install Python 3.11 via Homebrew?", default='yes'):
                    try:
                        result = run_with_spinner(
                            [brew_path, 'install', 'python@3.11'],
                            "Installing Python 3.11 (this may take a few minutes)",
                            success_msg="Python 3.11 installed!",
                            error_msg="Failed to install Python 3.11"
                        )
                        if result.returncode == 0:
                            reexec_with_python311()
                    except Exception as e:
                        print_error(f"Failed to install Python 3.11: {e}")
            else:
                # Homebrew not installed - offer to install it
                print_warning("Homebrew is not installed (required for Python 3.11 on Mac)")
                print()
                if prompt_yes_no("Install Homebrew?", default='yes'):
                    try:
                        # Run Homebrew installation script
                        brew_install_url = (
                            "https://raw.githubusercontent.com"
                            "/Homebrew/install/HEAD/install.sh"
                        )
                        brew_cmd = (
                            f'/bin/bash -c '
                            f'"$(curl -fsSL {brew_install_url})"'
                        )
                        result = run_with_spinner(
                            ['/bin/bash', '-c', brew_cmd],
                            "Installing Homebrew (this may take a few minutes)",
                            success_msg="Homebrew installed!",
                            error_msg="Failed to install Homebrew"
                        )
                        if result.returncode == 0:
                            print()
                            # Update PATH for this session so brew can be found
                            update_shell_path_for_homebrew()

                            # Get brew path (should work now)
                            brew_path = get_brew_path()
                            if not brew_path:
                                print_error("Homebrew installed but brew command not found")
                                print_info("Try manually: eval \"$($(get_homebrew_prefix)/bin/brew shellenv)\"")
                                print_info("Then: brew install python@3.11 && python3.11 setup.py")
                                sys.exit(1)

                            # Now install Python 3.11
                            result = run_with_spinner(
                                [brew_path, 'install', 'python@3.11'],
                                "Installing Python 3.11 (this may take a few minutes)",
                                success_msg="Python 3.11 installed!",
                                error_msg="Failed to install Python 3.11"
                            )
                            if result.returncode == 0:
                                reexec_with_python311()
                    except Exception as e:
                        print_error(f"Installation failed: {e}")
                        brew_manual = (
                            'Try manually: /bin/bash -c '
                            '"$(curl -fsSL https://raw.githubusercontent.com'
                            '/Homebrew/install/HEAD/install.sh)"'
                        )
                        print_info(brew_manual)
                        print_info(
                            "Then: brew install python@3.11 "
                            "&& python3.11 setup.py"
                        )
                else:
                    print_info("To install manually:")
                    brew_step1 = (
                        '  1. /bin/bash -c '
                        '"$(curl -fsSL https://raw.githubusercontent.com'
                        '/Homebrew/install/HEAD/install.sh)"'
                    )
                    print_info(brew_step1)
                    print_info("  2. brew install python@3.11")
                    print_info("  3. python3.11 setup.py")

        elif os_type == 'linux':
            # Detect package manager
            if shutil.which('dnf'):
                print()
                if prompt_yes_no("Install Python 3.11 via dnf?", default='yes'):
                    try:
                        result = run_with_spinner(
                            ['sudo', 'dnf', 'install', '-y', 'python3.11'],
                            "Installing Python 3.11",
                            success_msg="Python 3.11 installed!",
                            error_msg="Failed to install Python 3.11"
                        )
                        if result.returncode == 0:
                            reexec_with_python311()
                    except Exception as e:
                        print_error(f"Failed to install Python 3.11: {e}")
            elif shutil.which('apt'):
                print()
                if prompt_yes_no("Install Python 3.11 via apt?", default='yes'):
                    try:
                        run_with_spinner(
                            ['sudo', 'apt', 'update'],
                            "Updating package lists",
                            success_msg="Package lists updated"
                        )
                        result = run_with_spinner(
                            ['sudo', 'apt', 'install', '-y', 'python3.11', 'python3.11-venv'],
                            "Installing Python 3.11",
                            success_msg="Python 3.11 installed!",
                            error_msg="Failed to install Python 3.11"
                        )
                        if result.returncode == 0:
                            reexec_with_python311()
                    except Exception as e:
                        print_error(f"Failed to install Python 3.11: {e}")
            else:
                print_info("Please install Python 3.11 manually, then run: python3.11 setup.py")

        return False

    print_success(f"Python {version.major}.{version.minor} detected")
    return True


def check_venv_exists(project_root):
    """Check if virtual environment exists"""
    venv_path = project_root / 'backend' / 'venv'
    return venv_path.exists()


def _preferred_python():
    """Interpreter known to satisfy requirements.txt.

    Pinned packages (e.g. kokoro-onnx) predate Python 3.13, so a default
    `python3` of 3.13+ builds a venv pip can never satisfy. Prefer the
    newest known-good interpreter, fall back to whatever runs setup.
    """
    for name in ('python3.12', 'python3.11'):
        path = shutil.which(name)
        if path:
            return path
    v = sys.version_info
    if (v.major, v.minor) > (3, 12):
        print_warning(
            f"Running on Python {v.major}.{v.minor}; requirements are tested "
            "on 3.12 and some pins predate 3.13. If installs fail, "
            "`brew install python@3.12` and re-run setup."
        )
    return sys.executable


def _absolute_sqlite_url(project_root, database_url):
    """Anchor relative SQLite URLs at backend/.

    SQLite URLs are resolved against the process working directory, and
    setup runs from the repo root while the backend runs from backend/ —
    a relative URL silently opens a *different* (empty) database file.
    Absolute URLs behave identically everywhere.
    """
    scheme, sep, path = database_url.partition('://')
    if sep and scheme.startswith('sqlite') and path:
        if path.startswith('/'):
            # '/./x' is CWD-relative ('/./' collapses to CWD); genuinely
            # absolute paths and '/../x' are CWD-independent — leave those.
            stripped = path.lstrip('/')
            if not stripped.startswith('./'):
                return database_url
            rel = stripped[2:]
        else:
            rel = path
        abs_path = os.path.abspath(os.path.join(str(project_root / 'backend'), rel))
        return f'{scheme}:///{abs_path}'
    return database_url


def create_venv(project_root):
    """Create Python virtual environment"""
    venv_path = project_root / 'backend' / 'venv'
    python_bin = _preferred_python()
    print_info(f"Creating Python virtual environment (using {python_bin})...")

    try:
        subprocess.run([python_bin, '-m', 'venv', str(venv_path)], check=True)
        print_success("Virtual environment created")
        return True
    except subprocess.CalledProcessError as e:
        print_error(f"Failed to create virtual environment: {e}")
        return False


def get_venv_python(project_root):
    """Get the path to venv Python"""
    os_type = detect_os()
    if os_type == 'linux' or os_type == 'mac':
        return project_root / 'backend' / 'venv' / 'bin' / 'python'
    else:
        return project_root / 'backend' / 'venv' / 'Scripts' / 'python.exe'


def get_venv_pip(project_root):
    """Get the path to venv pip"""
    os_type = detect_os()
    if os_type == 'linux' or os_type == 'mac':
        return project_root / 'backend' / 'venv' / 'bin' / 'pip'
    else:
        return project_root / 'backend' / 'venv' / 'Scripts' / 'pip.exe'


def check_package_installed(pip_path, package_name, import_name):
    """Check if a Python package is installed in the venv"""
    try:
        # Use pip show to check if package is installed
        result = subprocess.run(
            [str(pip_path), 'show', package_name],
            capture_output=True,
            text=True
        )
        return result.returncode == 0
    except Exception:
        return False


def get_missing_packages(project_root):
    """Get list of missing Python packages"""
    pip_path = get_venv_pip(project_root)
    missing = []

    for package_name, import_name in REQUIRED_PACKAGES.items():
        if not check_package_installed(pip_path, package_name, import_name):
            missing.append(package_name)

    return missing


def install_dependencies(project_root, force_reinstall=False):
    """Install Python dependencies"""
    pip_path = get_venv_pip(project_root)
    requirements_path = project_root / 'backend' / 'requirements.txt'

    # First check what's missing
    missing = get_missing_packages(project_root)

    if not missing and not force_reinstall:
        print_success("All Python dependencies already installed")
        return True

    if missing:
        print_info(f"Missing packages: {', '.join(missing[:5])}{'...' if len(missing) > 5 else ''}")

    print_info("Installing Python dependencies from requirements.txt...")

    try:
        # Upgrade pip first
        subprocess.run(
            [str(pip_path), 'install', '--upgrade', 'pip'],
            capture_output=True, check=False
        )

        # Install all requirements
        result = subprocess.run(
            [str(pip_path), 'install', '-r', str(requirements_path)],
            capture_output=True,
            text=True
        )

        if result.returncode != 0:
            print_warning("Some packages may have failed to install")
            print_info(result.stderr[-500:] if len(result.stderr) > 500 else result.stderr)
        else:
            print_success("Dependencies installed successfully")

        # Verify critical packages
        critical = ['fastapi', 'uvicorn', 'sqlalchemy', 'bcrypt', 'pydantic']
        still_missing = []
        for pkg in critical:
            if not check_package_installed(pip_path, pkg, REQUIRED_PACKAGES.get(pkg, pkg)):
                still_missing.append(pkg)

        if still_missing:
            print_warning(f"Critical packages still missing: {', '.join(still_missing)}")
            return False

        return True
    except subprocess.CalledProcessError as e:
        print_error(f"Failed to install dependencies: {e}")
        return False


def install_single_package(project_root, package_name):
    """Install a single Python package"""
    pip_path = get_venv_pip(project_root)
    try:
        subprocess.run(
            [str(pip_path), 'install', package_name],
            capture_output=True, check=True
        )
        return True
    except subprocess.CalledProcessError:
        return False


def check_npm_installed():
    """Check if npm is installed"""
    try:
        subprocess.run(['npm', '--version'], capture_output=True, check=True)
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def check_git_installed():
    """Check if git is installed (required for version display in frontend)"""
    try:
        subprocess.run(['git', '--version'], capture_output=True, check=True)
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def get_npm_path():
    """Find npm even when it's not the Homebrew-Intel default at /usr/local/bin/npm."""
    npm_path = shutil.which('npm')
    if npm_path:
        return npm_path

    for candidate in ('/opt/homebrew/bin/npm', '/usr/local/bin/npm'):
        if Path(candidate).exists():
            return candidate

    return None


def get_git_path():
    """Find git for launchd's PATH — the backend shells out to it for version display."""
    git_path = shutil.which('git')
    if git_path:
        return git_path

    for candidate in ('/usr/bin/git', '/opt/homebrew/bin/git', '/usr/local/bin/git'):
        if Path(candidate).exists():
            return candidate

    return None


def get_redis_server_path():
    """Find redis-server even when Homebrew's opt bin is not on PATH."""
    redis_path = shutil.which('redis-server')
    if redis_path:
        return redis_path

    brew_path = get_brew_path()
    if brew_path:
        redis_path = Path(brew_path).resolve().parent.parent / 'opt' / 'redis' / 'bin' / 'redis-server'
        if redis_path.exists():
            return str(redis_path)

    for candidate in ('/opt/homebrew/opt/redis/bin/redis-server', '/usr/local/opt/redis/bin/redis-server'):
        if Path(candidate).exists():
            return candidate

    return None


def check_redis_installed():
    """Check if redis-server is installed."""
    return get_redis_server_path() is not None


def check_redis_running(host='127.0.0.1', port=6379):
    """Check if Redis is accepting TCP connections."""
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def install_redis():
    """Install Redis where the setup script can safely manage it."""
    os_type = detect_os()
    if check_redis_installed():
        return True

    if os_type == 'mac':
        brew_path = get_brew_path()
        if not brew_path:
            print_error("Redis is required but Homebrew was not found")
            print_info("Install Homebrew, then run: brew install redis")
            return False

        result = run_with_spinner(
            [brew_path, 'install', 'redis'],
            "Installing Redis",
            success_msg="Redis installed",
            error_msg="Failed to install Redis",
        )
        return result.returncode == 0

    if os_type == 'linux':
        print_error("Redis is required but redis-server was not found")
        print_info("Install Redis with your package manager, then rerun setup.")
        print_info("Examples: sudo apt install redis-server  OR  sudo dnf install redis")
        return False

    print_error("Redis is required but redis-server was not found")
    return False


def start_redis():
    """Start Redis if it is installed but not already running."""
    if check_redis_running():
        print_success("Redis is running")
        return True

    if not check_redis_installed():
        return False

    os_type = detect_os()
    if os_type == 'mac':
        brew_path = get_brew_path()
        if brew_path:
            subprocess.run([brew_path, 'services', 'start', 'redis'], capture_output=True, check=False)
            time.sleep(1)
            if check_redis_running():
                print_success("Redis started (managed by 'brew services' — auto-starts on login/reboot)")
                return True

    redis_server = get_redis_server_path()
    if not redis_server:
        return False

    subprocess.run([redis_server, '--daemonize', 'yes'], capture_output=True, check=False)
    time.sleep(1)
    if check_redis_running():
        print_success("Redis started as a plain background process")
        print_warning(
            "This will NOT auto-start after a reboot — install Homebrew and rerun "
            "setup so Redis can be managed by 'brew services' instead."
        )
        return True

    print_error("Redis is installed but could not be started")
    return False


def ensure_redis_available():
    """Install and start Redis so the backend can boot."""
    if check_redis_running():
        print_success("Redis is running")
        return True

    print_info("Redis is required for rate limits, WebSocket fan-out, and trading leadership.")
    if not check_redis_installed() and not install_redis():
        return False

    return start_redis()


def get_port_holder_pids(port):
    """Return process IDs listening on a TCP port, if lsof is available."""
    lsof_path = shutil.which('lsof')
    if not lsof_path:
        return []
    result = subprocess.run(
        [lsof_path, '-tiTCP:%s' % port, '-sTCP:LISTEN'],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return []
    return [pid.strip() for pid in result.stdout.splitlines() if pid.strip()]


def port_is_listening(port):
    """Check whether a TCP port is already listening."""
    if get_port_holder_pids(port):
        return True
    try:
        with socket.create_connection(('127.0.0.1', port), timeout=0.3):
            return True
    except OSError:
        return False


def ensure_runtime_ports_available(interactive=True):
    """Warn about or optionally clear ports used by the dev backend/frontend."""
    conflicts = []
    for name, port in [('backend API', 8100), ('frontend app', 5173)]:
        pids = get_port_holder_pids(port)
        if pids or port_is_listening(port):
            conflicts.append((name, port, pids))

    if not conflicts:
        return True

    for name, port, pids in conflicts:
        owner = ', '.join(pids) if pids else 'unknown process'
        print_warning(f"Port {port} ({name}) is already in use by {owner}.")

    if not interactive:
        return False

    if not prompt_yes_no("Stop conflicting processes so ZenithGrid can use ports 8100 and 5173?", default='no'):
        return False

    for _, _, pids in conflicts:
        for pid in pids:
            subprocess.run(['kill', pid], capture_output=True, check=False)
    time.sleep(1)

    return not any(port_is_listening(port) for _, port, _ in conflicts)


def check_node_modules_exists(project_root):
    """Check if frontend node_modules exists and has packages"""
    node_modules = project_root / 'frontend' / 'node_modules'
    if not node_modules.exists():
        return False
    # Check if it has some content (not empty)
    try:
        contents = list(node_modules.iterdir())
        return len(contents) > 10  # Should have many packages
    except Exception:
        return False


def install_frontend_dependencies(project_root, force_reinstall=False):
    """Install frontend dependencies"""
    frontend_path = project_root / 'frontend'

    # Check if already installed
    if check_node_modules_exists(project_root) and not force_reinstall:
        print_success("Frontend dependencies already installed")
        return True

    print_info("Installing frontend dependencies...")

    try:
        # NOTE: --userconfig drops the ambient user .npmrc. Any
        # `allow-scripts` entry there (e.g. placed by other tooling) is
        # forwarded into npm's git-dependency sub-install, where npm 11
        # rejects it as EALLOWSCRIPTS and the whole install fails. Our
        # dependencies are all public, so no user registry auth is needed.
        result = subprocess.run(
            ['npm', 'install', f'--userconfig={os.devnull}'],
            cwd=str(frontend_path),
            capture_output=True,
            text=True
        )

        if result.returncode != 0:
            print_warning("npm install had issues")
            print_info(result.stderr[-300:] if len(result.stderr) > 300 else result.stderr)
        else:
            print_success("Frontend dependencies installed")

        return check_node_modules_exists(project_root)
    except subprocess.CalledProcessError as e:
        print_error(f"Failed to install frontend dependencies: {e}")
        return False
    except FileNotFoundError:
        print_error("npm not found. Please install Node.js first.")
        return False


def initialize_database(project_root, db_config=None):
    """Initialize the database with all required tables.

    For PostgreSQL, uses SQLAlchemy Base.metadata.create_all() for schema creation.
    For SQLite, uses raw SQL (original behavior).

    Args:
        project_root: Project root Path
        db_config: Optional dict with 'db_backend' and 'database_url' keys
    """
    is_pg = db_config and db_config.get('db_backend') == 'postgres'

    if is_pg:
        print_info("Initializing PostgreSQL database via SQLAlchemy...")
        try:
            venv_python = get_venv_python(project_root)
            # Use a small inline script to create tables via SQLAlchemy
            init_script = (
                f"import sys; sys.path.insert(0, {str(project_root / 'backend')!r}); "
                "from app.database import Base, get_sync_engine; "
                "from app.models import *; "  # noqa
                "from sqlalchemy import text; "
                "engine = get_sync_engine(); "
                "conn = engine.connect(); "
                "[conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS {s}')) "
                "for s in ['auth','trading','reporting','social','content','system']]; "
                "conn.commit(); conn.close(); "
                "Base.metadata.create_all(engine); "
                "print('PostgreSQL domain schemas and tables created successfully')"
            )
            result = subprocess.run(
                [str(venv_python), '-c', init_script],
                capture_output=True, text=True, cwd=str(project_root / 'backend')
            )
            if result.returncode != 0:
                print_error(f"PostgreSQL init failed: {result.stderr}")
                return False
            print_success("PostgreSQL tables created via SQLAlchemy models")
            return True
        except Exception as e:
            print_error(f"Failed to initialize PostgreSQL: {e}")
            return False

    db_path = project_root / 'backend' / 'trading.db'

    print_info("Initializing database...")

    # Schema is created from the SQLAlchemy models via create_all() — the same
    # source of truth as the PostgreSQL branch and the runtime engine, so the
    # fresh-install schema can never drift from the models. SQLite has no named
    # schemas, so the 6 PostgreSQL domain schemas are flattened to None (mirrors
    # backend/tests/conftest.py). Guarded by tests/test_setup_schema_parity.py.
    venv_python = get_venv_python(project_root)
    init_script = (
        "import sys; sys.path.insert(0, 'backend'); "
        "from app.database import Base; "
        "from app.models import *; "  # noqa: F401,F403
        "from sqlalchemy import create_engine; "
        "engine = create_engine("
        "'sqlite:///" + str(db_path) + "', "
        "execution_options={'schema_translate_map': {"
        "'auth': None, 'trading': None, 'reporting': None, "
        "'social': None, 'content': None, 'system': None}}); "
        "Base.metadata.create_all(engine); "
        "print('SQLite schema created from models')"
    )
    result = subprocess.run(
        [str(venv_python), '-c', init_script],
        capture_output=True, text=True, cwd=str(project_root),
    )
    if result.returncode != 0:
        print_error(f"SQLite schema init failed: {result.stderr}")
        return False

    # Tables now exist (from the models). Seed default data below.
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    try:
        # Seed default content sources
        # Format: (source_key, name, type, url, website, description, channel_id, category)
        default_sources = [
            # ===== CryptoCurrency News =====
            (
                'bitcoin_magazine', 'Bitcoin Magazine', 'news',
                'https://bitcoinmagazine.com/feed',
                'https://bitcoinmagazine.com', 'Bitcoin news, analysis & culture',
                None, 'CryptoCurrency',
            ),
            (
                'beincrypto', 'BeInCrypto', 'news',
                'https://beincrypto.com/feed/',
                'https://beincrypto.com', 'Crypto news, guides & price analysis',
                None, 'CryptoCurrency',
            ),
            (
                'blockworks', 'Blockworks', 'news',
                'https://blockworks.co/feed',
                'https://blockworks.co', 'Crypto & DeFi institutional news',
                None, 'CryptoCurrency',
            ),
            (
                'coindesk', 'CoinDesk', 'news',
                'https://www.coindesk.com/arc/outboundfeeds/rss/',
                'https://www.coindesk.com', 'Crypto news & analysis',
                None, 'CryptoCurrency',
            ),
            (
                'cointelegraph', 'CoinTelegraph', 'news',
                'https://cointelegraph.com/rss',
                'https://cointelegraph.com', 'Blockchain & crypto news',
                None, 'CryptoCurrency',
            ),
            (
                'decrypt', 'Decrypt', 'news',
                'https://decrypt.co/feed',
                'https://decrypt.co', 'Web3 news & guides',
                None, 'CryptoCurrency',
            ),
            (
                'cryptoslate', 'CryptoSlate', 'news',
                'https://cryptoslate.com/feed/',
                'https://cryptoslate.com', 'Crypto news & data',
                None, 'CryptoCurrency',
            ),
            (
                'newsbtc', 'NewsBTC', 'news',
                'https://www.newsbtc.com/feed/',
                'https://www.newsbtc.com', 'Bitcoin & crypto news',
                None, 'CryptoCurrency',
            ),
            (
                'cryptopotato', 'CryptoPotato', 'news',
                'https://cryptopotato.com/feed/',
                'https://cryptopotato.com', 'Crypto news & analysis',
                None, 'CryptoCurrency',
            ),
            (
                'bitcoinist', 'Bitcoinist', 'news',
                'https://bitcoinist.com/feed/',
                'https://bitcoinist.com', 'Bitcoin & blockchain news',
                None, 'CryptoCurrency',
            ),
            (
                'u_today', 'U.Today', 'news',
                'https://u.today/rss',
                'https://u.today', 'Crypto market news',
                None, 'CryptoCurrency',
            ),
            (
                'coinjournal', 'CoinJournal', 'news',
                'https://coinjournal.net/feed/',
                'https://coinjournal.net', 'Crypto news & guides',
                None, 'CryptoCurrency',
            ),
            (
                'the_crypto_basic', 'The Crypto Basic', 'news',
                'https://thecryptobasic.com/feed/',
                'https://thecryptobasic.com', 'Crypto news & education',
                None, 'CryptoCurrency',
            ),
            (
                'crypto_briefing', 'Crypto Briefing', 'news',
                'https://cryptobriefing.com/feed/',
                'https://cryptobriefing.com', 'Crypto research & analysis',
                None, 'CryptoCurrency',
            ),
            (
                'watcher_guru', 'Watcher Guru', 'news',
                'https://watcher.guru/news/feed',
                'https://watcher.guru', 'Crypto & finance news',
                None, 'CryptoCurrency',
            ),
            (
                'blockchain_news', 'Blockchain.News', 'news',
                'https://blockchain.news/rss/',
                'https://blockchain.news', 'Blockchain & crypto news',
                None, 'CryptoCurrency',
            ),
            # CryptoCurrency Video sources
            (
                'coin_bureau', 'Coin Bureau', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCqK_GSMbpiV8spgD3ZGloSw',
                'https://www.youtube.com/@CoinBureau', 'Educational crypto content & analysis',
                'UCqK_GSMbpiV8spgD3ZGloSw', 'CryptoCurrency',
            ),
            (
                'benjamin_cowen', 'Benjamin Cowen', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCRvqjQPSeaWn-uEx-w0XOIg',
                'https://www.youtube.com/@intothecryptoverse', 'Technical analysis & market cycles',
                'UCRvqjQPSeaWn-uEx-w0XOIg', 'CryptoCurrency',
            ),
            (
                'altcoin_daily', 'Altcoin Daily', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCbLhGKVY-bJPcawebgtNfbw',
                'https://www.youtube.com/@AltcoinDaily', 'Daily crypto news & updates',
                'UCbLhGKVY-bJPcawebgtNfbw', 'CryptoCurrency',
            ),
            (
                'bankless', 'Bankless', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCAl9Ld79qaZxp9JzEOwd3aA',
                'https://www.youtube.com/@Bankless', 'Ethereum & DeFi ecosystem',
                'UCAl9Ld79qaZxp9JzEOwd3aA', 'CryptoCurrency',
            ),
            (
                'the_defiant', 'The Defiant', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCL0J4MLEdLP0-UyLu0hCktg',
                'https://www.youtube.com/@TheDefiant', 'DeFi news & interviews',
                'UCL0J4MLEdLP0-UyLu0hCktg', 'CryptoCurrency',
            ),
            (
                'crypto_banter', 'Crypto Banter', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCN9Nj4tjXbVTLYWN0EKly_Q',
                'https://www.youtube.com/@CryptoBanter', 'Live crypto shows & trading',
                'UCN9Nj4tjXbVTLYWN0EKly_Q', 'CryptoCurrency',
            ),
            (
                'datadash', 'DataDash', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCCatR7nWbYrkVXdxXb4cGXw',
                'https://www.youtube.com/@DataDash', 'Macro markets & crypto analysis',
                'UCCatR7nWbYrkVXdxXb4cGXw', 'CryptoCurrency',
            ),
            (
                'cryptosrus', 'CryptosRUs', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCI7M65p3A-D3P4v5qW8POxQ',
                'https://www.youtube.com/@CryptosRUs', 'Market analysis & project reviews',
                'UCI7M65p3A-D3P4v5qW8POxQ', 'CryptoCurrency',
            ),
            (
                'the_moon', 'The Moon', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCc4Rz_T9Sb1w5rqqo9pL1Og',
                'https://www.youtube.com/@TheMoonCarl', 'Daily Bitcoin analysis & news',
                'UCc4Rz_T9Sb1w5rqqo9pL1Og', 'CryptoCurrency',
            ),
            (
                'digital_asset_news', 'Digital Asset News', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCJgHxpqfhWEEjYH9cLXqhIQ',
                'https://www.youtube.com/@DigitalAssetNews', 'Bite-sized crypto news updates',
                'UCJgHxpqfhWEEjYH9cLXqhIQ', 'CryptoCurrency',
            ),
            (
                'paul_barron', 'Paul Barron Network', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UC4VPa7EOvObpyCRI4YKRQRw',
                'https://www.youtube.com/@paulbarronnetwork', 'Tech, AI & crypto intersection',
                'UC4VPa7EOvObpyCRI4YKRQRw', 'CryptoCurrency',
            ),
            (
                'lark_davis', 'Lark Davis', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCl2oCaw8hdR_kbqyqd2klIA',
                'https://www.youtube.com/@TheCryptoLark', 'Altcoin analysis & opportunities',
                'UCl2oCaw8hdR_kbqyqd2klIA', 'CryptoCurrency',
            ),
            (
                'pompliano', 'Anthony Pompliano', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCevXpeL8cNyAnww-NqJ4m2w',
                'https://www.youtube.com/@AnthonyPompliano', 'Bitcoin advocate & market commentary',
                'UCevXpeL8cNyAnww-NqJ4m2w', 'CryptoCurrency',
            ),
            (
                'whiteboard_crypto', 'Whiteboard Crypto', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCsYYksPHiGqXHPoHI-fm5sg',
                'https://www.youtube.com/@WhiteboardCrypto', 'Educational crypto explainers',
                'UCsYYksPHiGqXHPoHI-fm5sg', 'CryptoCurrency',
            ),
            # ===== AI News =====
            (
                'openai_blog', 'OpenAI Blog', 'news',
                'https://openai.com/blog/rss.xml',
                'https://openai.com/blog', 'OpenAI announcements & research',
                None, 'AI',
            ),
            (
                'mit_tech_ai', 'MIT Tech Review AI', 'news',
                'https://www.technologyreview.com/topic/artificial-intelligence/feed',
                'https://www.technologyreview.com/topic/artificial-intelligence', 'AI research & industry analysis',
                None, 'AI',
            ),
            (
                'the_ai_beat', 'VentureBeat AI', 'news',
                'https://venturebeat.com/category/ai/feed/',
                'https://venturebeat.com/category/ai', 'Enterprise AI news & analysis',
                None, 'AI',
            ),
            # AI Video sources
            (
                'two_minute_papers', 'Two Minute Papers', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCbfYPyITQ-7l4upoX8nvctg',
                'https://www.youtube.com/@TwoMinutePapers', 'AI research explained in short videos',
                'UCbfYPyITQ-7l4upoX8nvctg', 'AI',
            ),
            (
                'ai_explained', 'AI Explained', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCNJ1Ymd5yFuUPtn21xtRbbw',
                'https://www.youtube.com/@aiaborz', 'Clear AI news and explanations',
                'UCNJ1Ymd5yFuUPtn21xtRbbw', 'AI',
            ),
            (
                'matt_wolfe', 'Matt Wolfe', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCJtUOos_MwJa_Ewii-R3cJA',
                'https://www.youtube.com/@maborz', 'AI tools, news & tutorials',
                'UCJtUOos_MwJa_Ewii-R3cJA', 'AI',
            ),
            # ===== Finance News =====
            (
                'yahoo_finance_news', 'Yahoo Finance', 'news',
                'https://finance.yahoo.com/news/rssindex',
                'https://finance.yahoo.com', 'Financial news & market analysis',
                None, 'Finance',
            ),
            (
                'motley_fool', 'Motley Fool', 'news',
                'https://www.fool.com/feeds/index.aspx',
                'https://www.fool.com', 'Investing analysis & stock picks',
                None, 'Finance',
            ),
            (
                'kiplinger', 'Kiplinger', 'news',
                'https://www.kiplinger.com/feed/all',
                'https://www.kiplinger.com', 'Personal finance & investing advice',
                None, 'Finance',
            ),
            # Finance Video sources
            (
                'financial_times', 'Financial Times', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCoUxsWakJucWg46KW5RsvPw',
                'https://www.youtube.com/@FinancialTimes', 'Financial news and analysis',
                'UCoUxsWakJucWg46KW5RsvPw', 'Finance',
            ),
            (
                'graham_stephan', 'Graham Stephan', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCV6KDgJskWaEckne5aPA0aQ',
                'https://www.youtube.com/@GrahamStephan', 'Personal finance & investing',
                'UCV6KDgJskWaEckne5aPA0aQ', 'Finance',
            ),
            # ===== World News =====
            (
                'bbc_world', 'BBC World', 'news',
                'https://feeds.bbci.co.uk/news/world/rss.xml',
                'https://www.bbc.com/news/world', 'BBC international news',
                None, 'World',
            ),
            (
                'npr_world', 'NPR World', 'news',
                'https://feeds.npr.org/1004/rss.xml',
                'https://www.npr.org/sections/world', 'NPR international coverage',
                None, 'World',
            ),
            (
                'cbs_news_world', 'CBS News World', 'news',
                'https://www.cbsnews.com/latest/rss/world',
                'https://www.cbsnews.com/world', 'CBS world news',
                None, 'World',
            ),
            (
                'nbc_news_world', 'NBC News World', 'news',
                'https://feeds.nbcnews.com/nbcnews/public/world',
                'https://www.nbcnews.com/world', 'NBC world news',
                None, 'World',
            ),
            (
                'abc_news_world', 'ABC News World', 'news',
                'https://abcnews.go.com/abcnews/internationalheadlines',
                'https://abcnews.com/international', 'ABC international headlines',
                None, 'World',
            ),
            (
                'pbs_world', 'PBS NewsHour World', 'news',
                'https://www.pbs.org/newshour/feeds/rss/world',
                'https://www.pbs.org/newshour/world', 'PBS world coverage',
                None, 'World',
            ),
            (
                'voa_news', 'VOA News', 'news',
                'https://www.voanews.com/api/z-pqpevi$mqe',
                'https://www.voanews.com', 'Voice of America world news',
                None, 'World',
            ),
            (
                'global_voices', 'Global Voices', 'news',
                'https://globalvoices.org/feed/',
                'https://globalvoices.org', 'Citizen media & global news',
                None, 'World',
            ),
            (
                'rferl', 'RFE/RL', 'news',
                'https://www.rferl.org/api/z-pqpevi$mqe',
                'https://www.rferl.org', 'Radio Free Europe / Radio Liberty',
                None, 'World',
            ),
            (
                'africanews', 'Africanews', 'news',
                'https://www.africanews.com/feed',
                'https://www.africanews.com', 'African continent news',
                None, 'World',
            ),
            (
                'scmp', 'SCMP', 'news',
                'https://www.scmp.com/rss/91/feed',
                'https://www.scmp.com', 'South China Morning Post',
                None, 'World',
            ),
            # ===== Politics News =====
            (
                'npr_politics', 'NPR Politics', 'news',
                'https://feeds.npr.org/1014/rss.xml',
                'https://www.npr.org/sections/politics', 'NPR political coverage',
                None, 'Politics',
            ),
            (
                'the_hill', 'The Hill', 'news',
                'https://thehill.com/feed/',
                'https://thehill.com', 'US political news & policy',
                None, 'Politics',
            ),
            (
                'politico', 'Politico', 'news',
                'https://rss.politico.com/politics-news.xml',
                'https://www.politico.com', 'Political news & analysis',
                None, 'Politics',
            ),
            (
                'cbs_news_politics', 'CBS News Politics', 'news',
                'https://www.cbsnews.com/latest/rss/politics',
                'https://www.cbsnews.com/politics', 'CBS political coverage',
                None, 'Politics',
            ),
            (
                'nbc_news_politics', 'NBC News Politics', 'news',
                'https://feeds.nbcnews.com/nbcnews/public/politics',
                'https://www.nbcnews.com/politics', 'NBC political coverage',
                None, 'Politics',
            ),
            (
                'abc_news_politics', 'ABC News Politics', 'news',
                'https://abcnews.go.com/abcnews/politicsheadlines',
                'https://abcnews.com/politics', 'ABC political headlines',
                None, 'Politics',
            ),
            (
                'pbs_politics', 'PBS NewsHour Politics', 'news',
                'https://www.pbs.org/newshour/feeds/rss/politics',
                'https://www.pbs.org/newshour/politics', 'PBS political coverage',
                None, 'Politics',
            ),
            (
                'bbc_politics', 'BBC Politics', 'news',
                'https://feeds.bbci.co.uk/news/politics/rss.xml',
                'https://www.bbc.com/news/politics', 'BBC UK & global politics',
                None, 'Politics',
            ),
            # ===== Nation News =====
            (
                'npr_news', 'NPR News', 'news',
                'https://feeds.npr.org/1001/rss.xml',
                'https://www.npr.org', 'US national public radio news',
                None, 'Nation',
            ),
            (
                'pbs_newshour', 'PBS NewsHour', 'news',
                'https://www.pbs.org/newshour/feeds/rss/headlines',
                'https://www.pbs.org/newshour', 'In-depth US news',
                None, 'Nation',
            ),
            (
                'ap_news', 'AP News', 'news',
                'https://feedx.net/rss/ap.xml',
                'https://apnews.com', 'Associated Press top stories',
                None, 'Nation',
            ),
            (
                'cbs_news_us', 'CBS News US', 'news',
                'https://www.cbsnews.com/latest/rss/us',
                'https://www.cbsnews.com/us', 'CBS US news',
                None, 'Nation',
            ),
            (
                'nbc_news_us', 'NBC News US', 'news',
                'https://feeds.nbcnews.com/nbcnews/public/news',
                'https://www.nbcnews.com/us-news', 'NBC US news',
                None, 'Nation',
            ),
            (
                'abc_news_us', 'ABC News US', 'news',
                'https://abcnews.go.com/abcnews/usheadlines',
                'https://abcnews.com/us', 'ABC US headlines',
                None, 'Nation',
            ),
            # ===== Business News =====
            (
                'cnbc_business', 'CNBC', 'news',
                'https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10001147',
                'https://www.cnbc.com', 'Business & financial news',
                None, 'Business',
            ),
            (
                'business_insider', 'Business Insider', 'news',
                'https://www.businessinsider.com/rss',
                'https://www.businessinsider.com', 'Business & tech news',
                None, 'Business',
            ),
            (
                'bbc_business', 'BBC Business', 'news',
                'https://feeds.bbci.co.uk/news/business/rss.xml',
                'https://www.bbc.com/news/business', 'BBC business news',
                None, 'Business',
            ),
            (
                'npr_business', 'NPR Business', 'news',
                'https://feeds.npr.org/1006/rss.xml',
                'https://www.npr.org/sections/business', 'NPR business coverage',
                None, 'Business',
            ),
            (
                'cbs_news_business', 'CBS MoneyWatch', 'news',
                'https://www.cbsnews.com/latest/rss/moneywatch',
                'https://www.cbsnews.com/moneywatch', 'CBS financial news',
                None, 'Business',
            ),
            (
                'nbc_news_business', 'NBC News Business', 'news',
                'https://feeds.nbcnews.com/nbcnews/public/business',
                'https://www.nbcnews.com/business', 'NBC business news',
                None, 'Business',
            ),
            (
                'abc_news_business', 'ABC News Money', 'news',
                'https://abcnews.go.com/abcnews/moneyheadlines',
                'https://abcnews.com/business', 'ABC business headlines',
                None, 'Business',
            ),
            (
                'pbs_economy', 'PBS NewsHour Economy', 'news',
                'https://www.pbs.org/newshour/feeds/rss/economy',
                'https://www.pbs.org/newshour/economy', 'PBS economic coverage',
                None, 'Business',
            ),
            (
                'politico_economy', 'Politico Economy', 'news',
                'https://rss.politico.com/economy.xml',
                'https://www.politico.com/economy', 'Economic policy news',
                None, 'Business',
            ),
            # ===== Technology News =====
            (
                'engadget', 'Engadget', 'news',
                'https://www.engadget.com/rss.xml',
                'https://www.engadget.com', 'Consumer tech news & reviews',
                None, 'Technology',
            ),
            (
                'ars_technica', 'Ars Technica', 'news',
                'https://feeds.arstechnica.com/arstechnica/index',
                'https://arstechnica.com', 'Technology news & analysis',
                None, 'Technology',
            ),
            (
                'the_verge', 'The Verge', 'news',
                'https://www.theverge.com/rss/index.xml',
                'https://www.theverge.com', 'Tech, science & culture',
                None, 'Technology',
            ),
            (
                'wired', 'Wired', 'news',
                'https://www.wired.com/feed/rss',
                'https://www.wired.com', 'Technology & future trends',
                None, 'Technology',
            ),
            (
                'bbc_tech', 'BBC Tech', 'news',
                'https://feeds.bbci.co.uk/news/technology/rss.xml',
                'https://www.bbc.com/news/technology', 'BBC technology news',
                None, 'Technology',
            ),
            (
                'npr_tech', 'NPR Tech', 'news',
                'https://feeds.npr.org/1019/rss.xml',
                'https://www.npr.org/sections/technology', 'NPR technology coverage',
                None, 'Technology',
            ),
            (
                'cbs_news_tech', 'CBS News Tech', 'news',
                'https://www.cbsnews.com/latest/rss/technology',
                'https://www.cbsnews.com/technology', 'CBS tech news',
                None, 'Technology',
            ),
            (
                'nbc_news_tech', 'NBC News Tech', 'news',
                'https://feeds.nbcnews.com/nbcnews/public/tech',
                'https://www.nbcnews.com/tech-media', 'NBC tech news',
                None, 'Technology',
            ),
            (
                'abc_news_tech', 'ABC News Tech', 'news',
                'https://abcnews.go.com/abcnews/technologyheadlines',
                'https://abcnews.com/technology', 'ABC technology headlines',
                None, 'Technology',
            ),
            (
                'politico_tech', 'Politico Tech', 'news',
                'https://rss.politico.com/technology.xml',
                'https://www.politico.com/technology', 'Tech policy news',
                None, 'Technology',
            ),
            # ===== Entertainment News =====
            (
                'variety', 'Variety', 'news',
                'https://variety.com/feed/',
                'https://variety.com', 'Entertainment industry news',
                None, 'Entertainment',
            ),
            (
                'hollywood_reporter', 'Hollywood Reporter', 'news',
                'https://www.hollywoodreporter.com/feed/',
                'https://www.hollywoodreporter.com', 'Movies, TV & entertainment',
                None, 'Entertainment',
            ),
            (
                'deadline', 'Deadline', 'news',
                'https://deadline.com/feed/',
                'https://deadline.com', 'Entertainment industry breaking news',
                None, 'Entertainment',
            ),
            (
                'bbc_entertainment', 'BBC Entertainment', 'news',
                'https://feeds.bbci.co.uk/news/entertainment_and_arts/rss.xml',
                'https://www.bbc.com/news/entertainment_and_arts', 'BBC entertainment & arts',
                None, 'Entertainment',
            ),
            (
                'npr_culture', 'NPR Culture', 'news',
                'https://feeds.npr.org/1008/rss.xml',
                'https://www.npr.org/sections/culture', 'NPR arts & culture',
                None, 'Entertainment',
            ),
            (
                'cbs_news_entertainment', 'CBS News Entertainment', 'news',
                'https://www.cbsnews.com/latest/rss/entertainment',
                'https://www.cbsnews.com/entertainment', 'CBS entertainment news',
                None, 'Entertainment',
            ),
            (
                'abc_news_entertainment', 'ABC News Entertainment', 'news',
                'https://abcnews.go.com/abcnews/entertainmentheadlines',
                'https://abcnews.com/entertainment', 'ABC entertainment headlines',
                None, 'Entertainment',
            ),
            (
                'pbs_arts', 'PBS NewsHour Arts', 'news',
                'https://www.pbs.org/newshour/feeds/rss/arts',
                'https://www.pbs.org/newshour/arts', 'PBS arts coverage',
                None, 'Entertainment',
            ),
            # ===== Sports News =====
            (
                'espn', 'ESPN', 'news',
                'https://www.espn.com/espn/rss/news',
                'https://www.espn.com', 'Sports news & scores',
                None, 'Sports',
            ),
            (
                'cbs_sports', 'CBS Sports', 'news',
                'https://www.cbssports.com/rss/headlines/',
                'https://www.cbssports.com', 'Sports news & scores',
                None, 'Sports',
            ),
            (
                'yahoo_sports', 'Yahoo Sports', 'news',
                'https://sports.yahoo.com/rss/',
                'https://sports.yahoo.com', 'Sports news & analysis',
                None, 'Sports',
            ),
            (
                'bbc_sport', 'BBC Sport', 'news',
                'https://feeds.bbci.co.uk/sport/rss.xml',
                'https://www.bbc.com/sport', 'BBC sports coverage',
                None, 'Sports',
            ),
            (
                'npr_sports', 'NPR Sports', 'news',
                'https://feeds.npr.org/1055/rss.xml',
                'https://www.npr.org/sections/sports', 'NPR sports coverage',
                None, 'Sports',
            ),
            (
                'abc_news_sports', 'ABC News Sports', 'news',
                'https://abcnews.go.com/abcnews/sportsheadlines',
                'https://abcnews.com/sports', 'ABC sports headlines',
                None, 'Sports',
            ),
            # ===== Science News =====
            (
                'science_daily', 'Science Daily', 'news',
                'https://www.sciencedaily.com/rss/all.xml',
                'https://www.sciencedaily.com', 'Breaking science news',
                None, 'Science',
            ),
            (
                'nasa', 'NASA', 'news',
                'https://www.nasa.gov/rss/dyn/breaking_news.rss',
                'https://www.nasa.gov', 'Space & science updates',
                None, 'Science',
            ),
            (
                'quanta_magazine', 'Quanta Magazine', 'news',
                'https://www.quantamagazine.org/feed/',
                'https://www.quantamagazine.org', 'Math, physics & CS research',
                None, 'Science',
            ),
            (
                'sciencealert', 'ScienceAlert', 'news',
                'https://www.sciencealert.com/feed',
                'https://www.sciencealert.com', 'Science news & discoveries',
                None, 'Science',
            ),
            (
                'futurism', 'Futurism', 'news',
                'https://futurism.com/feed',
                'https://futurism.com', 'Science & future tech',
                None, 'Science',
            ),
            (
                'live_science', 'Live Science', 'news',
                'https://www.livescience.com/feeds/all',
                'https://www.livescience.com', 'Science news & features',
                None, 'Science',
            ),
            (
                'space_com', 'Space.com', 'news',
                'https://www.space.com/feeds/all',
                'https://www.space.com', 'Space & astronomy news',
                None, 'Science',
            ),
            (
                'smithsonian', 'Smithsonian Magazine', 'news',
                'https://www.smithsonianmag.com/rss/latest_articles/',
                'https://www.smithsonianmag.com', 'Science, history & culture',
                None, 'Science',
            ),
            (
                'bbc_science', 'BBC Science', 'news',
                'https://feeds.bbci.co.uk/news/science_and_environment/rss.xml',
                'https://www.bbc.com/news/science_and_environment', 'BBC science & environment news',
                None, 'Science',
            ),
            (
                'npr_science', 'NPR Science', 'news',
                'https://feeds.npr.org/1007/rss.xml',
                'https://www.npr.org/sections/science', 'NPR science coverage',
                None, 'Science',
            ),
            (
                'cbs_news_science', 'CBS News Science', 'news',
                'https://www.cbsnews.com/latest/rss/science',
                'https://www.cbsnews.com/science', 'CBS News science reporting',
                None, 'Science',
            ),
            (
                'nbc_news_science', 'NBC News Science', 'news',
                'https://feeds.nbcnews.com/nbcnews/public/science',
                'https://www.nbcnews.com/science', 'NBC News science coverage',
                None, 'Science',
            ),
            (
                'pbs_science', 'PBS NewsHour Science', 'news',
                'https://www.pbs.org/newshour/feeds/rss/science',
                'https://www.pbs.org/newshour/science', 'PBS science reporting',
                None, 'Science',
            ),
            # ===== Health News =====
            (
                'stat_news', 'STAT News', 'news',
                'https://www.statnews.com/feed/',
                'https://www.statnews.com', 'Health & pharma reporting',
                None, 'Health',
            ),
            (
                'npr_health', 'NPR Health', 'news',
                'https://feeds.npr.org/103537970/rss.xml',
                'https://www.npr.org/sections/health', 'Public health news',
                None, 'Health',
            ),
            (
                'science_daily_health', 'Science Daily Health', 'news',
                'https://www.sciencedaily.com/rss/health_medicine.xml',
                'https://www.sciencedaily.com', 'Health & medicine research',
                None, 'Health',
            ),
            (
                'the_lancet', 'The Lancet', 'news',
                'https://www.thelancet.com/rssfeed/lancet_online.xml',
                'https://www.thelancet.com', 'Medical journal articles',
                None, 'Health',
            ),
            (
                'nature_medicine', 'Nature Medicine', 'news',
                'https://www.nature.com/nm.rss',
                'https://www.nature.com/nm', 'Medical research journal',
                None, 'Health',
            ),
            (
                'genetic_engineering_news', 'Genetic Engineering News', 'news',
                'https://www.genengnews.com/feed/',
                'https://www.genengnews.com', 'Genetics & biotech news',
                None, 'Health',
            ),
            (
                'who_news', 'WHO News', 'news',
                'https://www.who.int/rss-feeds/news-english.xml',
                'https://www.who.int', 'World Health Organization',
                None, 'Health',
            ),
            (
                'nutrition_org', 'Nutrition.org', 'news',
                'https://nutrition.org/feed/',
                'https://nutrition.org', 'Nutrition science & research',
                None, 'Health',
            ),
            (
                'self_wellness', 'SELF', 'news',
                'https://www.self.com/feed/rss',
                'https://www.self.com', 'Wellness & fitness',
                None, 'Health',
            ),
            (
                'bbc_health', 'BBC Health', 'news',
                'https://feeds.bbci.co.uk/news/health/rss.xml',
                'https://www.bbc.com/news/health', 'BBC health news',
                None, 'Health',
            ),
            (
                'cbs_news_health', 'CBS News Health', 'news',
                'https://www.cbsnews.com/latest/rss/health',
                'https://www.cbsnews.com/health', 'CBS News health reporting',
                None, 'Health',
            ),
            (
                'nbc_news_health', 'NBC News Health', 'news',
                'https://feeds.nbcnews.com/nbcnews/public/health',
                'https://www.nbcnews.com/health', 'NBC News health coverage',
                None, 'Health',
            ),
            (
                'abc_news_health', 'ABC News Health', 'news',
                'https://abcnews.go.com/abcnews/healthheadlines',
                'https://abcnews.go.com/Health', 'ABC News health reporting',
                None, 'Health',
            ),
            (
                'pbs_health', 'PBS NewsHour Health', 'news',
                'https://www.pbs.org/newshour/feeds/rss/health',
                'https://www.pbs.org/newshour/health', 'PBS health reporting',
                None, 'Health',
            ),
            (
                'politico_healthcare', 'Politico Healthcare', 'news',
                'https://rss.politico.com/healthcare.xml',
                'https://www.politico.com/healthcare', 'Healthcare policy news',
                None, 'Health',
            ),
            # ===== World =====
            (
                'wion', 'WION', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCWEIPvoxRwn6llPOIn555rQ',
                'https://www.youtube.com/@WIONews', 'World Is One News - international coverage',
                'UCWEIPvoxRwn6llPOIn555rQ', 'World',
            ),
            (
                'dw_news', 'DW News', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCknLrEdhRCp1aegoMqRaCZg',
                'https://www.youtube.com/@daborintv', 'Deutsche Welle international news',
                'UCknLrEdhRCp1aegoMqRaCZg', 'World',
            ),
            (
                'channel4_news', 'Channel 4 News', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCTrQ7HXWRRxr7OsOtodr2_w',
                'https://www.youtube.com/@Channel4News', 'UK-based international news coverage',
                'UCTrQ7HXWRRxr7OsOtodr2_w', 'World',
            ),
            # ===== Nation =====
            (
                'pbs_newshour_yt', 'PBS NewsHour', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UC6ZFN9Tx6xh-skXCuRHCDpQ',
                'https://www.youtube.com/@PBSNewsHour', 'In-depth US national news',
                'UC6ZFN9Tx6xh-skXCuRHCDpQ', 'Nation',
            ),
            (
                'nbc_news', 'NBC News', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCeY0bbntWzzVIaj2z3QigXg',
                'https://www.youtube.com/@NBCNews', 'Major US network news',
                'UCeY0bbntWzzVIaj2z3QigXg', 'Nation',
            ),
            (
                'abc_news', 'ABC News', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCBi2mrWuNuyYy4gbM6fU18Q',
                'https://www.youtube.com/@ABCNews', 'Major US network news',
                'UCBi2mrWuNuyYy4gbM6fU18Q', 'Nation',
            ),
            # ===== Business =====
            (
                'cnbc_yt', 'CNBC', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCvJJ_dzjViJCoLf5uKUTwoA',
                'https://www.youtube.com/@CNBC', 'Business and financial news',
                'UCvJJ_dzjViJCoLf5uKUTwoA', 'Business',
            ),
            (
                'bloomberg', 'Bloomberg Television', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCIALMKvObZNtJ6AmdCLP7Lg',
                'https://www.youtube.com/@bloombergtv', 'Global business and financial news',
                'UCIALMKvObZNtJ6AmdCLP7Lg', 'Business',
            ),
            (
                'yahoo_finance', 'Yahoo Finance', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCEAZeUIeJs0IjQiqTCdVSIg',
                'https://www.youtube.com/@YahooFinance', 'Financial news and market analysis',
                'UCEAZeUIeJs0IjQiqTCdVSIg', 'Business',
            ),
            # ===== Technology =====
            (
                'mkbhd', 'Marques Brownlee', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCBJycsmduvYEL83R_U4JriQ',
                'https://www.youtube.com/@mkbhd', 'Tech reviews and commentary',
                'UCBJycsmduvYEL83R_U4JriQ', 'Technology',
            ),
            (
                'linus_tech_tips', 'Linus Tech Tips', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCXuqSBlHAE6Xw-yeJA0Tunw',
                'https://www.youtube.com/@LinusTechTips', 'Tech reviews and builds',
                'UCXuqSBlHAE6Xw-yeJA0Tunw', 'Technology',
            ),
            (
                'the_verge_yt', 'The Verge', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCddiUEpeqJcYeBxX1IVBKvQ',
                'https://www.youtube.com/@TheVerge', 'Technology news and reviews',
                'UCddiUEpeqJcYeBxX1IVBKvQ', 'Technology',
            ),
            # ===== Entertainment =====
            (
                'screen_junkies', 'Screen Junkies', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCOpcACMWblDls9Z6GERVi1A',
                'https://www.youtube.com/@ScreenJunkies', 'Movie commentary and Honest Trailers',
                'UCOpcACMWblDls9Z6GERVi1A', 'Entertainment',
            ),
            (
                'collider', 'Collider', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UC5hX0jtOEAobccb2dvSnYbw',
                'https://www.youtube.com/@Collider', 'Movies and TV discussion',
                'UC5hX0jtOEAobccb2dvSnYbw', 'Entertainment',
            ),
            (
                'ign', 'IGN', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCKy1dAqELo0zrOtPkf0eTMw',
                'https://www.youtube.com/@IGN', 'Gaming and entertainment news',
                'UCKy1dAqELo0zrOtPkf0eTMw', 'Entertainment',
            ),
            # ===== Sports =====
            (
                'espn_yt', 'ESPN', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCiWLfSweyRNmLpgEHekhoAg',
                'https://www.youtube.com/@espn', 'Sports news and highlights',
                'UCiWLfSweyRNmLpgEHekhoAg', 'Sports',
            ),
            (
                'cbs_sports_yt', 'CBS Sports', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCja8sZ2T4ylIqjggA1Zuukg',
                'https://www.youtube.com/@CBSSports', 'Sports coverage and analysis',
                'UCja8sZ2T4ylIqjggA1Zuukg', 'Sports',
            ),
            (
                'pat_mcafee', 'The Pat McAfee Show', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCxcTeAKWJca6XyJ37_ZoKIQ',
                'https://www.youtube.com/@ThePatMcAfeeShow', 'Sports talk and commentary',
                'UCxcTeAKWJca6XyJ37_ZoKIQ', 'Sports',
            ),
            # ===== Science =====
            (
                'veritasium', 'Veritasium', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCHnyfMqiRRG1u-2MsSQLbXA',
                'https://www.youtube.com/@veritasium', 'Science education and experiments',
                'UCHnyfMqiRRG1u-2MsSQLbXA', 'Science',
            ),
            (
                'kurzgesagt', 'Kurzgesagt', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCsXVk37bltHxD1rDPwtNM8Q',
                'https://www.youtube.com/@kurzgesagt', 'Animated science explainers',
                'UCsXVk37bltHxD1rDPwtNM8Q', 'Science',
            ),
            (
                'smarter_every_day', 'SmarterEveryDay', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UC6107grRI4m0o2-emgoDnAA',
                'https://www.youtube.com/@smartereveryday', 'Science and engineering exploration',
                'UC6107grRI4m0o2-emgoDnAA', 'Science',
            ),
            # ===== Health =====
            (
                'doctor_mike', 'Doctor Mike', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UC0QHWhjbe5fGJEPz3sVb6nw',
                'https://www.youtube.com/@DoctorMike', 'Medical education and health advice',
                'UC0QHWhjbe5fGJEPz3sVb6nw', 'Health',
            ),
            (
                'medlife_crisis', 'Medlife Crisis', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UCgRBRE1DUP2w7HTH9j_L4OQ',
                'https://www.youtube.com/@MedlifeCrisis', 'Medical topics from a cardiologist',
                'UCgRBRE1DUP2w7HTH9j_L4OQ', 'Health',
            ),
            (
                'dr_eric_berg', 'Dr. Eric Berg DC', 'video',
                'https://www.youtube.com/feeds/videos.xml?channel_id=UC3w193M5tYPJqF0Hi-7U-2g',
                'https://www.youtube.com/@drberg', 'Health and nutrition advice',
                'UC3w193M5tYPJqF0Hi-7U-2g', 'Health',
            ),
        ]
        for source in default_sources:
            idempotent_insert(
                cursor, "content_sources",
                ["source_key", "name", "type", "url", "website",
                 "description", "channel_id", "category", "is_system", "is_enabled"],
                source + (True, True),
                unique_columns=["source_key"],
            )

        conn.commit()
        print_success("Database tables created")
        return True

    except Exception as e:
        conn.rollback()
        print_error(f"Failed to initialize database: {e}")
        return False
    finally:
        conn.close()


def get_existing_admin_user(project_root):
    """Get existing admin user info from database if exists

    Returns:
        tuple: (email, display_name) or (None, None) if no admin exists
    """
    db_path = project_root / 'backend' / 'trading.db'

    if not db_path.exists():
        return None, None

    try:
        conn = sqlite3.connect(str(db_path))
        cursor = conn.cursor()

        # Get first admin user
        cursor.execute("""
            SELECT email, display_name
            FROM users
            WHERE is_superuser = 1
            ORDER BY created_at
            LIMIT 1
        """)
        result = cursor.fetchone()
        conn.close()

        if result:
            return result[0], result[1]
    except Exception:
        pass

    return None, None


def get_existing_admin_user_id(project_root):
    """Get the first existing admin user ID from the database."""
    db_path = project_root / 'backend' / 'trading.db'

    if not db_path.exists():
        return None

    try:
        conn = sqlite3.connect(str(db_path))
        cursor = conn.cursor()
        cursor.execute("""
            SELECT id
            FROM users
            WHERE is_superuser = 1
            ORDER BY created_at
            LIMIT 1
        """)
        result = cursor.fetchone()
        conn.close()

        if result:
            return result[0]
    except Exception:
        pass

    return None


def create_admin_user(project_root, email, password, display_name=None):
    """Create the initial admin user and return the user_id.

    Delegates to app.services.admin_bootstrap.create_admin_user (the single
    shared implementation, also used by the compiled-binary CLI path
    `zenithgrid --create-admin`) via a venv-Python subprocess, since setup.py's
    own process doesn't have the app's dependencies (SQLAlchemy, bcrypt)
    importable. Going through the ORM also fixes a latent bug in the previous
    implementation here, which hardcoded a SQLite path and so silently created
    the admin user in the wrong database on a Postgres-configured install.
    """
    venv_python = get_venv_python(project_root)
    script = (
        f"import asyncio, sys; sys.path.insert(0, {str(project_root / 'backend')!r}); "
        "from app.database import async_session_maker; "
        "from app.services.admin_bootstrap import create_admin_user\n"
        "async def main():\n"
        "    async with async_session_maker() as db:\n"
        # return_existing: a rerun of setup.py with the same admin email
        # (e.g. after a crash) shouldn't hard-fail -- marks an unverified
        # existing user email-verified for local setup and returns them.
        f"        user = await create_admin_user(db, {email!r}, {password!r}, {display_name!r}, "
        "if_exists='return_existing')\n"
        "        print(f'READY:{user.id}')\n"
        "asyncio.run(main())\n"
    )
    result = subprocess.run(
        [str(venv_python), '-c', script],
        capture_output=True, text=True, cwd=str(project_root / 'backend')
    )

    if result.returncode != 0:
        print_error(f"Failed to create admin user: {result.stderr}")
        return None

    output = result.stdout.strip()
    if output.startswith('READY:'):
        print_success(f"Admin user '{email}' ready")
        return int(output.split(':', 1)[1])

    print_error(f"Unexpected output creating admin user: {output}")
    return None


def seed_rbac_defaults(project_root, admin_user_id):
    """Seed default RBAC groups, roles, permissions and assign admin user."""
    db_path = project_root / 'backend' / 'trading.db'
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    try:
        # Built-in groups
        groups = [
            ("System Owners", "System owner(s). Full access to everything.", 1),
            ("Administrators", "System administrators. Manage users, groups, RBAC, settings.", 1),
            ("Traders", "Active traders. Full trading access, manage own bots/positions.", 1),
            ("Observers", "Read-only observers. Can view but not modify.", 1),
        ]
        for name, desc, is_sys in groups:
            idempotent_insert(
                cursor, "groups", ["name", "description", "is_system"],
                (name, desc, is_sys), unique_columns=["name"],
            )

        # Built-in roles
        roles = [
            ("super_admin", "Full system access.", 1, 1),
            ("admin", "System administration.", 1, 1),
            ("trader", "Full trading access.", 1, 0),
            ("viewer", "Read-only access.", 1, 0),
        ]
        for name, desc, is_sys, req_mfa in roles:
            idempotent_insert(
                cursor, "roles", ["name", "description", "is_system", "requires_mfa"],
                (name, desc, is_sys, req_mfa), unique_columns=["name"],
            )

        # Permissions
        perms = [
            "bots:read", "bots:write", "bots:delete",
            "positions:read", "positions:write",
            "orders:read", "orders:write",
            "accounts:read", "accounts:write",
            "reports:read", "reports:write", "reports:delete",
            "templates:read", "templates:write", "templates:delete",
            "settings:read", "settings:write",
            "blacklist:read", "blacklist:write",
            "news:read", "news:write",
            "system:monitor", "system:restart", "system:shutdown",
            "admin:users", "admin:groups", "admin:roles", "admin:permissions",
            "games:play", "games:multiplayer",
            "preferences:write",
        ]
        for p in perms:
            idempotent_insert(
                cursor, "permissions", ["name"], (p,), unique_columns=["name"],
            )

        conn.commit()

        # Assign super_admin role -> all permissions
        cursor.execute("SELECT id FROM roles WHERE name = 'super_admin'")
        sa_role = cursor.fetchone()
        if sa_role:
            for p in perms:
                cursor.execute("SELECT id FROM permissions WHERE name = ?", (p,))
                pid = cursor.fetchone()
                if pid:
                    idempotent_insert(
                        cursor, "role_permissions", ["role_id", "permission_id"],
                        (sa_role[0], pid[0]), unique_columns=["role_id", "permission_id"],
                    )

        # Assign roles to groups
        group_role_map = {
            "System Owners": "super_admin",
            "Administrators": "admin",
            "Traders": "trader",
            "Observers": "viewer",
        }
        for gname, rname in group_role_map.items():
            cursor.execute("SELECT id FROM groups WHERE name = ?", (gname,))
            gid = cursor.fetchone()
            cursor.execute("SELECT id FROM roles WHERE name = ?", (rname,))
            rid = cursor.fetchone()
            if gid and rid:
                idempotent_insert(
                    cursor, "group_roles", ["group_id", "role_id"],
                    (gid[0], rid[0]), unique_columns=["group_id", "role_id"],
                )

        # Assign admin user to System Owners group
        if admin_user_id:
            cursor.execute("SELECT id FROM groups WHERE name = 'System Owners'")
            so_id = cursor.fetchone()
            if so_id:
                idempotent_insert(
                    cursor, "user_groups", ["user_id", "group_id"],
                    (admin_user_id, so_id[0]), unique_columns=["user_id", "group_id"],
                )

        conn.commit()
        print_success("RBAC defaults seeded (groups, roles, permissions)")
        return True

    except Exception as e:
        conn.rollback()
        print_error(f"Failed to seed RBAC defaults: {e}")
        return False
    finally:
        conn.close()


def seed_coin_categorizations(project_root, user_id):
    """Seed initial coin categorizations with AI-reviewed safety assessments"""
    db_path = project_root / 'backend' / 'trading.db'

    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    try:
        # Check if any GLOBAL categorizations already exist (user_id IS NULL)
        cursor.execute("SELECT COUNT(*) FROM blacklisted_coins WHERE user_id IS NULL")
        existing_count = cursor.fetchone()[0]

        if existing_count > 0:
            print_info(f"Global coin categorizations already exist ({existing_count} coins)")
            return True

        # Comprehensive coin categorizations synced from database_seeds.py
        coin_categories = [
            ('00', 'Meme coin, no clear utility or development'),
            ('1INCH', '[APPROVED] Leading DEX aggregator, strong utility, active dev'),
            ('2Z', '[QUESTIONABLE] Limited adoption, unclear long-term viability'),
            ('A8', '[QUESTIONABLE] Low market presence, uncertain fundamentals'),
            ('AAVE', '[APPROVED] Top DeFi lending protocol, proven track record'),
            ('ABT', '[BORDERLINE] Declining relevance, limited recent progress'),
            ('ACH', '[QUESTIONABLE] Payment focus but limited merchant adoption'),
            ('ACS', '[QUESTIONABLE] Niche market, uncertain competitive position'),
            ('ACX', '[QUESTIONABLE] New project, unproven market fit'),
            ('ADA', '[BORDERLINE] Slow development, losing ground to competitors'),
            ('AERGO', '[QUESTIONABLE] Limited adoption, enterprise focus struggling'),
            ('AERO', '[QUESTIONABLE] New DEX token, unproven sustainability'),
            ('AGLD', 'Gaming token with questionable utility'),
            ('AIOZ', '[QUESTIONABLE] CDN market crowded, limited differentiation'),
            ('AKT', '[BORDERLINE] Cloud computing niche, slow adoption'),
            ('ALCX', '[QUESTIONABLE] DeFi protocol with limited TVL growth'),
            ('ALEO', '[BORDERLINE] Privacy focus but mainnet still developing'),
            ('ALEPH', '[QUESTIONABLE] Decentralized cloud, limited market traction'),
            ('ALGO', '[BORDERLINE] Strong tech but ecosystem growth stagnant'),
            ('ALICE', 'Gaming metaverse token, speculative hype'),
            ('ALLO', '[QUESTIONABLE] New protocol, unproven adoption'),
            ('ALT', '[QUESTIONABLE] Restaking narrative but execution uncertain'),
            ('AMP', '[QUESTIONABLE] Payment collateral but limited real usage'),
            ('ANKR', '[BORDERLINE] Infrastructure play but competitive market'),
            ('APE', 'Meme/NFT token, no sustainable utility'),
            ('API3', '[QUESTIONABLE] Oracle space dominated by Chainlink'),
            ('APR', '[QUESTIONABLE] New project, unclear market position'),
            ('APT', '[APPROVED] Strong L1 with Meta backing, active ecosystem'),
            ('ARB', '[APPROVED] Leading Ethereum L2, strong TVL and adoption'),
            ('ARKM', '[QUESTIONABLE] AI narrative but unclear differentiation'),
            ('ARPA', '[QUESTIONABLE] Privacy computing, limited real adoption'),
            ('ASM', '[QUESTIONABLE] Gaming token with uncertain utility'),
            ('AST', '[QUESTIONABLE] Telecom blockchain, niche market'),
            ('ASTER', '[QUESTIONABLE] Polkadot parachain with limited traction'),
            ('ATH', '[QUESTIONABLE] New project, unproven fundamentals'),
            ('ATOM', '[APPROVED] Cosmos hub, strong interchain ecosystem'),
            ('AUCTION', '[QUESTIONABLE] Parachain auction token, limited utility'),
            ('AUDD', '[QUESTIONABLE] Stablecoin with limited adoption'),
            ('AUDIO', '[BORDERLINE] Music streaming but slow user growth'),
            ('AURORA', '[QUESTIONABLE] NEAR EVM but limited ecosystem growth'),
            ('AVAX', '[APPROVED] Strong L1 ecosystem, institutional adoption'),
            ('AVNT', '[QUESTIONABLE] Enterprise blockchain, limited traction'),
            ('AVT', '[QUESTIONABLE] Supply chain focus, niche market'),
            ('AWE', '[QUESTIONABLE] New project, uncertain market fit'),
            ('AXL', '[BORDERLINE] Cross-chain infrastructure, competitive space'),
            ('AXS', '[QUESTIONABLE] Gaming token, declining player base'),
            ('B3', '[QUESTIONABLE] New project, unproven utility'),
            ('BADGER', '[QUESTIONABLE] Bitcoin DeFi but limited growth'),
            ('BAL', '[BORDERLINE] DEX protocol but losing market share'),
            ('BAND', '[QUESTIONABLE] Oracle protocol overshadowed by Chainlink'),
            ('BARD', '[QUESTIONABLE] Unclear utility, limited adoption and development'),
            ('BAT', '[BORDERLINE] Declining relevance, Brave browser growth stalled'),
            ('BCH', '[BORDERLINE] Bitcoin fork, limited adoption vs BTC'),
            ('BERA', '[QUESTIONABLE] New project, unproven utility and adoption'),
            ('BICO', '[QUESTIONABLE] Limited traction, overshadowed by competitors'),
            ('BIGTIME', '[QUESTIONABLE] Gaming token, unclear long-term viability'),
            ('BIO', '[QUESTIONABLE] New DeSci project, unproven model'),
            ('BLAST', '[QUESTIONABLE] Controversial launch, yield sustainability concerns'),
            ('BLUR', '[BORDERLINE] NFT marketplace declining, OpenSea competition'),
            ('BLZ', '[QUESTIONABLE] Limited adoption, unclear competitive advantage'),
            ('BNB', '[APPROVED] Major exchange token, strong utility and ecosystem'),
            ('BNKR', '[QUESTIONABLE] New project, limited track record'),
            ('BNT', '[BORDERLINE] Bancor declining relevance in DeFi space'),
            ('BOBA', '[QUESTIONABLE] L2 solution overshadowed by major competitors'),
            ('BOBBOB', 'Meme coin, no real utility or purpose'),
            ('BONK', 'Meme coin, speculative with no utility'),
            ('BTC', '[APPROVED] Digital gold, store of value, network effect'),
            ('BTRST', '[QUESTIONABLE] Braintrust declining, limited platform growth'),
            ('C98', '[QUESTIONABLE] Coin98 wallet, limited differentiation'),
            ('CAKE', '[BORDERLINE] PancakeSwap declining TVL, BSC dependency'),
            ('CBETH', '[APPROVED] Coinbase ETH staking, legitimate utility'),
            ('CELR', '[QUESTIONABLE] Celer Network limited adoption vs competitors'),
            ('CFG', '[QUESTIONABLE] Centrifuge niche use case, limited adoption'),
            ('CGLD', '[APPROVED] Celo mobile-first blockchain, real-world use'),
            ('CHZ', '[BORDERLINE] Chiliz sports tokens declining interest'),
            ('CLANKER', 'Meme/social token, no fundamental utility'),
            ('CLV', '[QUESTIONABLE] Clover Finance limited traction, unclear value'),
            ('COMP', '[APPROVED] Compound DeFi protocol, established lending'),
            ('COOKIE', 'Meme token, no real utility or purpose'),
            ('CORECHAIN', '[QUESTIONABLE] New blockchain, unproven adoption'),
            ('COSMOSDYDX', '[APPROVED] dYdX derivatives DEX, strong trading volume'),
            ('COTI', '[QUESTIONABLE] Payment solution, limited merchant adoption'),
            ('COW', '[BORDERLINE] CoW Protocol MEV protection, niche utility'),
            ('CRO', '[BORDERLINE] Crypto.com token, reduced rewards program'),
            ('CRV', '[APPROVED] Curve Finance major DEX, DeFi infrastructure'),
            ('CTSI', '[QUESTIONABLE] Cartesi limited adoption, unclear advantage'),
            ('CTX', '[QUESTIONABLE] Cryptex Finance limited traction'),
            ('CVC', '[QUESTIONABLE] Civic identity, limited real-world adoption'),
            ('CVX', '[BORDERLINE] Convex Finance declining TVL, Curve dependency'),
            ('DAI', '[APPROVED] Decentralized stablecoin, DeFi cornerstone'),
            ('DASH', '[BORDERLINE] Privacy coin, regulatory concerns, declining use'),
            ('DBR', '[QUESTIONABLE] New DeFi token, limited track record'),
            ('DEGEN', 'Meme coin, speculative with no utility'),
            ('DEXT', '[QUESTIONABLE] DEXTools utility token, niche use case'),
            ('DIA', '[QUESTIONABLE] Oracle solution, overshadowed by Chainlink'),
            ('DIMO', '[QUESTIONABLE] IoT vehicle data, unproven business model'),
            ('DNT', '[QUESTIONABLE] District0x limited adoption, unclear utility'),
            ('DOGE', 'Meme coin, no real utility beyond speculation'),
            ('DOGINME', 'Meme coin derivative, no fundamental value'),
            ('DOLO', '[QUESTIONABLE] New project, limited information and adoption'),
            ('DOT', '[APPROVED] Strong parachain ecosystem, active development'),
            ('DRIFT', '[QUESTIONABLE] New DeFi protocol, unproven long-term viability'),
            ('EDGE', '[QUESTIONABLE] Privacy focus but limited adoption, niche market'),
            ('EGLD', '[BORDERLINE] Solid tech but losing ground to competitors'),
            ('EIGEN', '[QUESTIONABLE] Early stage restaking protocol, high risk'),
            ('ELA', '[QUESTIONABLE] Declining relevance, limited ecosystem growth'),
            ('ENA', '[QUESTIONABLE] Synthetic dollar protocol, regulatory uncertainty'),
            ('ENS', '[APPROVED] Essential Ethereum infrastructure, clear utility'),
            ('EOS', '[BORDERLINE] Lost momentum to newer L1s, declining activity'),
            ('ERA', '[BORDERLINE] zkSync ecosystem token, competitive L2 space'),
            ('ETC', '[BORDERLINE] Multiple 51% attacks, security concerns'),
            ('ETH', '[APPROVED] #2 crypto, massive ecosystem, DeFi foundation'),
            ('ETHFI', '[QUESTIONABLE] Liquid staking derivative, crowded market'),
            ('EUL', '[QUESTIONABLE] Lending protocol governance, limited adoption'),
            ('EURC', '[APPROVED] Circle EUR stablecoin, regulatory compliant'),
            ('FAI', '[QUESTIONABLE] Obscure project, limited information available'),
            ('FARM', '[QUESTIONABLE] DeFi aggregator, declining TVL and activity'),
            ('FARTCOIN', 'Meme coin, no real utility'),
            ('FET', '[APPROVED] AI/ML blockchain, strong partnerships, active dev'),
            ('FIDA', '[QUESTIONABLE] Solana DEX token, limited market share'),
            ('FIL', '[BORDERLINE] Decentralized storage, slow adoption vs competitors'),
            ('FIS', '[QUESTIONABLE] Liquid staking, overshadowed by Lido'),
            ('FLOCK', '[QUESTIONABLE] New AI training protocol, unproven model'),
            ('FLOKI', 'Meme coin derivative, speculative only'),
            ('FLOW', '[BORDERLINE] NFT-focused blockchain, declining NFT market'),
            ('FLR', '[QUESTIONABLE] Flare Network utility token, limited adoption'),
            ('FLUID', '[QUESTIONABLE] DeFi lending protocol, early stage'),
            ('FORT', '[QUESTIONABLE] Forta network security, niche use case'),
            ('FORTH', '[QUESTIONABLE] Ampleforth governance, complex tokenomics'),
            ('FOX', '[QUESTIONABLE] ShapeShift DAO token, declining exchange relevance'),
            ('G', '[QUESTIONABLE] Gravity bridge token, limited ecosystem'),
            ('GFI', '[QUESTIONABLE] Goldfinch credit protocol, regulatory risks'),
            ('GHST', '[QUESTIONABLE] Gaming token, speculative NFT game economy'),
            ('GIGA', '[QUESTIONABLE] Meme-adjacent token, limited utility'),
            ('GLM', '[BORDERLINE] Distributed computing, slow adoption'),
            ('GMT', '[QUESTIONABLE] Move-to-earn token, unsustainable model'),
            ('GNO', '[APPROVED] Gnosis ecosystem, prediction markets, active dev'),
            ('GODS', '[QUESTIONABLE] Gaming token, volatile game economy'),
            ('GRT', '[APPROVED] Web3 indexing protocol, essential infrastructure'),
            ('GST', '[QUESTIONABLE] Green Satoshi Token, unsustainable tokenomics'),
            ('GTC', '[QUESTIONABLE] Gitcoin governance, funding model uncertainty'),
            ('HBAR', '[APPROVED] Enterprise adoption, strong governance council'),
            ('HFT', '[QUESTIONABLE] Hashflow DEX token, competitive market'),
            ('HIGH', '[QUESTIONABLE] Highstreet metaverse, speculative gaming'),
            ('HNT', '[BORDERLINE] IoT network, migration challenges to Solana'),
            ('HOME', '[QUESTIONABLE] Real estate tokenization, early stage'),
            ('HONEY', '[QUESTIONABLE] DeFi yield farming, high risk protocol'),
            ('HOPR', '[QUESTIONABLE] Privacy network, limited adoption'),
            ('ICP', '[BORDERLINE] Internet Computer, controversial but active dev'),
            ('IDEX', '[QUESTIONABLE] DEX token, losing market share'),
            ('ILV', '[QUESTIONABLE] Gaming token, limited adoption, high volatility'),
            ('IMX', '[APPROVED] Leading NFT/gaming L2, strong partnerships, active dev'),
            ('INDEX', '[BORDERLINE] DeFi index protocol, niche use case, limited growth'),
            ('INJ', '[APPROVED] DEX protocol with real utility, growing ecosystem'),
            ('INV', '[QUESTIONABLE] Inverse Finance, past exploit history, small market'),
            ('IO', '[QUESTIONABLE] New project, unclear long-term utility'),
            ('IOTX', '[BORDERLINE] IoT blockchain, slow adoption, niche market'),
            ('IP', '[QUESTIONABLE] Story Protocol, very new, unproven model'),
            ('IRYS', '[BORDERLINE] Data storage, niche use case, limited adoption'),
            ('JASMY', '[QUESTIONABLE] IoT data, unclear utility, heavy token unlocks'),
            ('JITOSOL', '[APPROVED] Solana liquid staking, growing TVL, solid utility'),
            ('JTO', '[APPROVED] Jito Network, Solana MEV/staking, strong fundamentals'),
            ('KAITO', '[QUESTIONABLE] AI search, very new, unproven market fit'),
            ('KARRAT', '[QUESTIONABLE] Gaming infrastructure, new project, unclear adoption'),
            ('KAVA', '[BORDERLINE] Cosmos DeFi, declining relevance vs competitors'),
            ('KERNEL', '[QUESTIONABLE] New project, limited information, unproven'),
            ('KEYCAT', '[QUESTIONABLE] Gaming token, very new, unclear utility'),
            ('KITE', '[QUESTIONABLE] New project, limited adoption, unclear roadmap'),
            ('KMNO', '[QUESTIONABLE] New token, limited information available'),
            ('KNC', '[BORDERLINE] Kyber Network, declining vs newer DEX aggregators'),
            ('KRL', '[QUESTIONABLE] Kryll trading bots, niche market, limited growth'),
            ('KSM', '[APPROVED] Kusama parachain network, active development'),
            ('KTA', '[QUESTIONABLE] New project, unclear utility and adoption'),
            ('L3', '[QUESTIONABLE] New L3 project, unproven technology stack'),
            ('LA', '[QUESTIONABLE] New project, limited information, unclear utility'),
            ('LAYER', '[QUESTIONABLE] New infrastructure project, unproven adoption'),
            ('LCX', '[BORDERLINE] Regulated exchange token, limited global reach'),
            ('LDO', '[APPROVED] Lido liquid staking, dominant market position'),
            ('LINEA', '[APPROVED] ConsenSys L2, strong backing, growing ecosystem'),
            ('LINK', '[APPROVED] Leading oracle network, essential DeFi infrastructure'),
            ('LOKA', '[QUESTIONABLE] Gaming token, limited adoption, high volatility'),
            ('LPT', '[APPROVED] Livepeer video streaming, real utility, growing use'),
            ('LQTY', '[APPROVED] Liquity protocol governance, solid DeFi fundamentals'),
            ('LRC', '[BORDERLINE] Loopring L2, declining vs other scaling solutions'),
            ('LRDS', '[QUESTIONABLE] New project, limited information available'),
            ('LSETH', '[APPROVED] Liquid staking ETH, growing DeFi utility'),
            ('LTC', '[APPROVED] Established cryptocurrency, payment utility, longevity'),
            ('MAGIC', '[QUESTIONABLE] Gaming ecosystem token, limited real adoption'),
            ('MAMO', '[QUESTIONABLE] New project, unclear utility and roadmap'),
            ('MANA', '[QUESTIONABLE] Metaverse hype faded, declining user activity'),
            ('MANTLE', '[APPROVED] BitDAO L2, strong treasury, active development'),
            ('MASK', '[BORDERLINE] Web3 social, niche use case, slow adoption'),
            ('MATH', '[BORDERLINE] Multi-chain wallet, competitive market'),
            ('MDT', '[QUESTIONABLE] Data economy token, unclear adoption metrics'),
            ('ME', '[QUESTIONABLE] Magic Eden token, NFT market dependency'),
            ('MET', '[QUESTIONABLE] Metronome, limited adoption, unclear utility'),
            ('METIS', '[APPROVED] Ethereum L2, growing DeFi ecosystem, solid tech'),
            ('MINA', '[APPROVED] Zero-knowledge blockchain, unique tech, active dev'),
            ('MKR', '[APPROVED] MakerDAO governance, established DeFi protocol'),
            ('MLN', '[BORDERLINE] Enzyme Protocol, niche asset management use case'),
            ('MNDE', '[QUESTIONABLE] Marinade DAO token, limited utility beyond governance'),
            ('MOG', 'Meme coin with no fundamental utility or purpose'),
            ('MON', 'Meme coin derivative, purely speculative asset'),
            ('MOODENG', 'Meme coin based on hippo, no real use case'),
            ('MORPHO', '[APPROVED] Innovative DeFi lending protocol, strong development'),
            ('MPLX', '[BORDERLINE] Metaplex governance token, limited broader utility'),
            ('MSOL', '[APPROVED] Marinade staked SOL, legitimate liquid staking token'),
            ('NCT', '[QUESTIONABLE] Polyswarm utility token, niche cybersecurity use'),
            ('NEAR', '[APPROVED] Layer-1 blockchain, strong dev activity, real adoption'),
            ('NEON', '[BORDERLINE] Neon EVM token, limited ecosystem compared to rivals'),
            ('NEWT', 'Meme coin with amphibian theme, no utility'),
            ('NKN', '[QUESTIONABLE] Decentralized internet project, slow adoption'),
            ('NMR', '[BORDERLINE] Numeraire hedge fund token, very niche use case'),
            ('NOICE', 'Meme coin with social media theme, no substance'),
            ('NOM', 'Meme coin derivative, purely speculative trading'),
            ('OCEAN', '[APPROVED] Data marketplace protocol, AI narrative, active dev'),
            ('OGN', '[BORDERLINE] Origin Protocol token, declining DeFi relevance'),
            ('OMNI', '[QUESTIONABLE] Cross-chain protocol, heavy competition in space'),
            ('ONDO', '[APPROVED] RWA tokenization platform, strong institutional focus'),
            ('OP', '[APPROVED] Optimism L2 token, major Ethereum scaling solution'),
            ('ORCA', '[BORDERLINE] Solana DEX token, overshadowed by Jupiter/Raydium'),
            ('OSMO', '[APPROVED] Osmosis DEX, leading Cosmos ecosystem exchange'),
            ('OXT', '[QUESTIONABLE] Orchid VPN token, limited adoption and usage'),
            ('PAX', '[BORDERLINE] Paxos Standard stablecoin, regulatory uncertainties'),
            ('PAXG', '[APPROVED] Gold-backed token by Paxos, regulated asset'),
            ('PENDLE', '[APPROVED] Yield trading protocol, innovative DeFi mechanics'),
            ('PENGU', 'Pudgy Penguins meme coin, no fundamental value'),
            ('PEPE', 'Meme coin based on frog, purely speculative'),
            ('PERP', '[APPROVED] Perpetual Protocol DEX, solid derivatives platform'),
            ('PIRATE', 'Meme coin with pirate theme, no real utility'),
            ('PLU', '[QUESTIONABLE] Pluton rewards token, limited merchant adoption'),
            ('PNG', '[QUESTIONABLE] Pangolin DEX token, Avalanche ecosystem decline'),
            ('PNUT', 'Peanut meme coin, viral but no substance'),
            ('POL', '[APPROVED] Polygon ecosystem token, major L2 scaling solution'),
            ('POLS', '[QUESTIONABLE] Polkastarter launchpad token, declining relevance'),
            ('POND', '[QUESTIONABLE] Marlin Protocol token, limited network adoption'),
            ('POPCAT', 'Cat meme coin, purely speculative trading asset'),
            ('POWR', '[QUESTIONABLE] Power Ledger energy token, slow real adoption'),
            ('PRCL', '[QUESTIONABLE] Parcl real estate protocol, unproven market fit'),
            ('PRIME', '[QUESTIONABLE] Echelon Prime gaming token, speculative sector'),
            ('PRO', '[QUESTIONABLE] Propy real estate token, limited transaction volume'),
            ('PROMPT', '[QUESTIONABLE] AI prompt marketplace, unproven business model'),
            ('PROVE', '[QUESTIONABLE] ProveAI verification token, early stage project'),
            ('PUMP', 'Pump.fun meme coin launcher token, speculative'),
            ('PUNDIX', '[QUESTIONABLE] Pundi X payments token, limited merchant adoption'),
            ('PYR', '[QUESTIONABLE] Vulcan Forged gaming token, niche gaming focus'),
            ('PYTH', '[APPROVED] Oracle network, strong institutional partnerships'),
            ('QI', '[QUESTIONABLE] Benqi lending protocol, limited beyond Avalanche'),
            ('QNT', '[APPROVED] Quant network interoperability, enterprise adoption'),
            ('RAD', '[QUESTIONABLE] Radicle code collaboration, limited developer uptake'),
            ('RARE', '[QUESTIONABLE] NFT gaming declining, limited adoption'),
            ('RARI', '[QUESTIONABLE] NFT marketplace overshadowed by OpenSea'),
            ('RECALL', '[QUESTIONABLE] Unclear utility, limited market presence'),
            ('RED', '[QUESTIONABLE] Vague project goals, minimal development'),
            ('RENDER', '[APPROVED] Strong GPU rendering utility, growing AI demand'),
            ('REQ', '[BORDERLINE] Payment protocol, slow adoption growth'),
            ('REZ', '[QUESTIONABLE] New project, unproven utility'),
            ('RLC', '[BORDERLINE] Decentralized computing, limited traction'),
            ('RLS', '[QUESTIONABLE] Gaming token, unclear competitive edge'),
            ('RONIN', '[APPROVED] Axie Infinity sidechain, proven gaming utility'),
            ('ROSE', '[APPROVED] Privacy-focused blockchain, active development'),
            ('RPL', '[APPROVED] Rocket Pool ETH staking, strong fundamentals'),
            ('RSC', '[QUESTIONABLE] Limited information, unclear roadmap'),
            ('RSR', '[BORDERLINE] Stablecoin protocol, regulatory uncertainty'),
            ('S', '[QUESTIONABLE] Vague ticker, unclear project identity'),
            ('SAFE', '[APPROVED] Multi-sig wallet infrastructure, proven utility'),
            ('SAND', '[BORDERLINE] Metaverse gaming, declining interest'),
            ('SAPIEN', '[QUESTIONABLE] Social platform, limited user adoption'),
            ('SD', '[QUESTIONABLE] Stader Labs, competitive staking market'),
            ('SEAM', '[QUESTIONABLE] New DeFi project, unproven model'),
            ('SEI', '[APPROVED] Trading-focused L1, strong backing'),
            ('SHDW', '[BORDERLINE] Decentralized storage, competitive market'),
            ('SHIB', 'Meme coin, no fundamental utility'),
            ('SHPING', '[QUESTIONABLE] Shopping rewards, limited adoption'),
            ('SKL', '[BORDERLINE] Ethereum scaling, competitive L2 space'),
            ('SKY', '[APPROVED] MakerDAO rebrand, established DeFi protocol'),
            ('SNX', '[APPROVED] Synthetic assets protocol, proven DeFi utility'),
            ('SOL', '[APPROVED] Major L1 blockchain, strong ecosystem'),
            ('SPA', '[QUESTIONABLE] Sperax stablecoin, limited market share'),
            ('SPELL', '[QUESTIONABLE] Abracadabra Money, declining TVL'),
            ('SPK', '[QUESTIONABLE] Spark Protocol, new lending platform'),
            ('SPX', '[QUESTIONABLE] Speculation token, unclear fundamentals'),
            ('SQD', '[QUESTIONABLE] Data indexing, niche market'),
            ('STG', '[APPROVED] Stargate cross-chain bridge, proven utility'),
            ('STORJ', '[BORDERLINE] Decentralized storage, competitive market'),
            ('STRK', '[APPROVED] Starknet L2 scaling, strong technology'),
            ('STX', '[APPROVED] Bitcoin L2, unique value proposition'),
            ('SUI', '[APPROVED] High-performance L1, strong development'),
            ('SUKU', '[QUESTIONABLE] Supply chain tracking, limited adoption'),
            ('SUP', '[QUESTIONABLE] SuperRare NFT platform, declining market'),
            ('SUPER', '[QUESTIONABLE] Gaming platform, competitive market'),
            ('SUSHI', '[BORDERLINE] DEX protocol, losing market share'),
            ('SWELL', '[QUESTIONABLE] Liquid staking, competitive market'),
            ('SWFTC', '[QUESTIONABLE] Cross-chain swaps, limited differentiation'),
            ('SXT', '[QUESTIONABLE] Space and Time, unproven market fit'),
            ('SYND', '[QUESTIONABLE] Syndicate DAO, unclear utility'),
            ('SYRUP', '[QUESTIONABLE] DeFi yield farming, high risk'),
            ('T', '[APPROVED] Threshold Network, proven privacy tech'),
            ('TAO', '[APPROVED] Bittensor AI network, growing utility'),
            ('TIA', '[APPROVED] Celestia modular blockchain, innovative tech'),
            ('TIME', '[QUESTIONABLE] Declining DeFi relevance, limited current utility'),
            ('TNSR', '[BORDERLINE] Solana NFT marketplace, niche but functional'),
            ('TON', '[APPROVED] Telegram integration, active development, growing'),
            ('TOSHI', 'Meme coin derivative, no substantial utility'),
            ('TOWNS', '[QUESTIONABLE] Social experiment token, unclear long-term value'),
            ('TRAC', '[BORDERLINE] Supply chain focus, limited adoption progress'),
            ('TRB', '[QUESTIONABLE] Oracle project overshadowed by Chainlink'),
            ('TREE', '[QUESTIONABLE] Environmental token, unproven business model'),
            ('TROLL', 'Obvious meme coin, no real utility'),
            ('TRU', '[BORDERLINE] DeFi lending, competitive market position'),
            ('TRUMP', 'Political meme coin, pure speculation'),
            ('TRUST', '[QUESTIONABLE] Vague utility, limited development activity'),
            ('TURBO', 'AI-generated meme coin, no fundamentals'),
            ('UMA', '[APPROVED] Synthetic assets protocol, proven DeFi utility'),
            ('UNI', '[APPROVED] Leading DEX, strong fundamentals, active dev'),
            ('USD1', '[QUESTIONABLE] New stablecoin, unproven stability mechanism'),
            ('USDS', '[BORDERLINE] Stablecoin variant, regulatory uncertainty'),
            ('USDT', '[APPROVED] Dominant stablecoin despite transparency concerns'),
            ('USELESS', 'Name says it all, meme token'),
            ('VARA', '[QUESTIONABLE] New blockchain, unproven adoption'),
            ('VELO', '[BORDERLINE] Payments focus, limited market penetration'),
            ('VET', '[APPROVED] Enterprise blockchain, real-world partnerships'),
            ('VOXEL', '[QUESTIONABLE] Gaming metaverse, declining NFT interest'),
            ('VTHO', '[BORDERLINE] VeChain gas token, tied to VET success'),
            ('VVV', '[QUESTIONABLE] New project, unclear utility and adoption'),
            ('W', '[QUESTIONABLE] Wormhole token, bridge security concerns'),
            ('WAXL', '[BORDERLINE] Wrapped Axelar, depends on bridge adoption'),
            ('WCT', '[QUESTIONABLE] Waves ecosystem token, platform struggles'),
            ('WELL', '[QUESTIONABLE] Health/wellness token, unproven model'),
            ('WIF', 'Dog-themed meme coin, no utility'),
            ('WLD', '[QUESTIONABLE] Worldcoin privacy concerns, regulatory issues'),
            ('WLFI', 'Trump-related DeFi token, political risk'),
            ('WMTX', '[QUESTIONABLE] Wrapped token, limited independent utility'),
            ('XAN', '[QUESTIONABLE] New project, unclear value proposition'),
            ('XCN', '[QUESTIONABLE] Chain protocol, competitive L1 space'),
            ('XLM', '[APPROVED] Stellar payments, institutional partnerships'),
            ('XPL', '[QUESTIONABLE] Limited information, unclear utility'),
            ('XRP', '[APPROVED] Major payments crypto, regulatory clarity'),
            ('XSGD', '[BORDERLINE] Singapore dollar stablecoin, regional use'),
            ('XTZ', '[BORDERLINE] Tezos blockchain, slow adoption growth'),
            ('XYO', '[QUESTIONABLE] Location oracle, limited real adoption'),
            ('YB', '[QUESTIONABLE] New yield token, unproven sustainability'),
            ('YFI', '[APPROVED] DeFi yield farming pioneer, strong protocol'),
            ('ZEC', '[APPROVED] Privacy coin, proven technology, niche use'),
            ('ZEN', '[BORDERLINE] Privacy blockchain, regulatory headwinds'),
            ('ZETA', '[BORDERLINE] Cross-chain protocol, early development'),
            ('ZETACHAIN', '[BORDERLINE] Same as ZETA, interoperability focus'),
            ('ZK', '[QUESTIONABLE] Generic ZK token, unclear differentiation'),
            ('ZKC', '[QUESTIONABLE] ZK competitor, crowded scaling space'),
            ('ZORA', '[BORDERLINE] NFT protocol, declining NFT market interest'),
            ('ZRO', '[APPROVED] LayerZero omnichain protocol, strong dev activity'),
            ('ZRX', '[BORDERLINE] 0x protocol solid but declining DEX relevance'),
        ]

        # Insert all categorizations as GLOBAL entries (user_id = NULL)
        # These are visible to all users and managed by admins only
        for symbol, reason in coin_categories:
            idempotent_insert(
                cursor, "blacklisted_coins",
                ["user_id", "symbol", "reason", "created_at"],
                (None, symbol, reason, _utcnow_sql()),
                unique_columns=["user_id", "symbol"],
            )

        conn.commit()
        print_success(f"Seeded {len(coin_categories)} coin categorizations")
        return True

    except Exception as e:
        conn.rollback()
        print_error(f"Failed to seed coin categorizations: {e}")
        return False
    finally:
        conn.close()


def create_coinbase_account(project_root, user_id, api_key_name, api_private_key):
    """Create a Coinbase exchange account for the user in the database"""
    db_path = project_root / 'backend' / 'trading.db'

    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    try:
        # Check if user already has a Coinbase account
        cursor.execute("""
            SELECT id FROM accounts
            WHERE user_id = ? AND type = 'cex' AND exchange = 'coinbase'
              AND COALESCE(is_paper_trading, 0) = 0
        """, (user_id,))
        existing = cursor.fetchone()

        if existing:
            # Update existing account
            cursor.execute("""
                UPDATE accounts
                SET api_key_name = ?, api_private_key = ?, updated_at = ?
                WHERE id = ?
            """, (api_key_name, api_private_key, _utcnow_sql(), existing[0]))
            print_success("Coinbase account credentials updated")
        else:
            # Create new account
            cursor.execute("""
                INSERT INTO accounts (user_id, name, type, exchange, api_key_name, api_private_key,
                                     is_default, is_active, speculative_allocation_pct, created_at, updated_at)
                VALUES (?, 'Coinbase (Primary)', 'cex', 'coinbase', ?, ?, 1, 1, 0.0, ?, ?)
            """, (user_id, api_key_name, api_private_key, _utcnow_sql(), _utcnow_sql()))
            print_success("Coinbase account created")

        conn.commit()
        return True

    except Exception as e:
        conn.rollback()
        print_error(f"Failed to create Coinbase account: {e}")
        return False
    finally:
        conn.close()


def create_paper_trading_account(project_root, user_id):
    """Create a default paper trading account for the user"""
    db_path = project_root / 'backend' / 'trading.db'

    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()

    try:
        # Check if user already has a paper trading account
        cursor.execute("""
            SELECT id FROM accounts
            WHERE user_id = ? AND is_paper_trading = 1
        """, (user_id,))
        existing = cursor.fetchone()

        if existing:
            print_info("Paper trading account already exists")
            return True

        # Create paper trading account with initial balances
        import json
        initial_balances = json.dumps({
            "BTC": 0.01,      # Start with 0.01 BTC
            "ETH": 0.0,
            "USD": 1000.0,    # Start with $1000 USD
            "USDC": 0.0,
            "USDT": 0.0
        })

        cursor.execute("""
            INSERT INTO accounts (user_id, name, type, exchange, is_default, is_active,
                                 is_paper_trading, paper_balances, speculative_allocation_pct, created_at, updated_at)
            VALUES (?, 'Paper Trading Account', 'cex', 'coinbase', 1, 1, 1, ?, 0.0, ?, ?)
        """, (user_id, initial_balances, _utcnow_sql(), _utcnow_sql()))

        conn.commit()
        print_success("Paper trading account created with $1000 USD and 0.01 BTC")
        return True

    except Exception as e:
        conn.rollback()
        print_error(f"Failed to create paper trading account: {e}")
        return False
    finally:
        conn.close()


def prompt_for_coinbase_credentials():
    """Prompt user for Coinbase CDP API credentials"""
    print()
    print_header("Coinbase Exchange Configuration")
    print()
    print_info("To trade on Coinbase, you need CDP (Coinbase Developer Platform) API credentials.")
    print_info("Get your API credentials at: https://portal.cdp.coinbase.com/projects")
    print()
    print_info("You need:")
    print("  1. API Key Name (looks like: organizations/.../apiKeys/...)")
    print("  2. Private Key (EC private key in PEM format)")
    print()

    if not prompt_yes_no("Configure Coinbase API credentials now?", default='yes'):
        print_info("You can configure Coinbase credentials later in Settings after login.")
        return None, None

    print()
    api_key_name = prompt_input("API Key Name (organizations/.../apiKeys/...)")

    print()
    print_info("For the private key, you can either:")
    print("  1. Paste the key directly (with \\n for newlines)")
    print("  2. Provide a file path to the .pem file")
    print()

    key_input = prompt_input("Private key or path to .pem file")

    # Check if it's a file path
    if key_input and not key_input.startswith('-----BEGIN'):
        key_path = Path(key_input).expanduser()
        if key_path.exists():
            try:
                with open(key_path, 'r') as f:
                    api_private_key = f.read().strip()
                print_success(f"Read private key from {key_path}")
            except Exception as e:
                print_error(f"Failed to read key file: {e}")
                return None, None
        else:
            # Could be raw base64 key or key with escaped newlines
            api_private_key = key_input.replace('\\n', '\n')
            # If it's just the raw base64 without PEM headers, wrap it
            if not api_private_key.startswith('-----BEGIN'):
                # Coinbase uses EC private keys
                api_private_key = f"-----BEGIN EC PRIVATE KEY-----\n{api_private_key}\n-----END EC PRIVATE KEY-----"
                print_info("Wrapped raw key in PEM format")
    else:
        # Direct key input with PEM headers
        api_private_key = key_input.replace('\\n', '\n') if key_input else None

    if not api_key_name or not api_private_key:
        print_warning("Incomplete credentials provided")
        return None, None

    return api_key_name, api_private_key


def parse_existing_env(env_path):
    """Parse existing .env file and return dict of key-value pairs"""
    if not env_path.exists():
        return {}

    env_vars = {}
    try:
        with open(env_path, 'r') as f:
            for line in f:
                line = line.strip()
                # Skip comments and empty lines
                if not line or line.startswith('#'):
                    continue
                # Parse key=value pairs
                if '=' in line:
                    key, value = line.split('=', 1)
                    env_vars[key.strip()] = value.strip()
    except Exception:
        pass
    return env_vars


def get_existing_jwt_secret(env_path):
    """Extract JWT_SECRET_KEY from existing .env file if it exists"""
    env_vars = parse_existing_env(env_path)
    return env_vars.get('JWT_SECRET_KEY')


def get_existing_encryption_key(env_path):
    """Extract ENCRYPTION_KEY from existing .env file if it exists"""
    env_vars = parse_existing_env(env_path)
    return env_vars.get('ENCRYPTION_KEY')


def _env_config_value(config, existing_env, key, default=""):
    """Return a new config value or preserve the existing .env value on reruns."""
    value = config.get(key)
    if value:
        return value
    return existing_env.get(key.upper(), default)


def generate_env_file(project_root, config):
    """Generate the .env file with provided configuration"""
    env_path = project_root / 'backend' / '.env'
    # A fresh binary distribution ships just the zenithgrid/zenithgrid-installer
    # binaries with no backend/ subdirectory yet -- a git clone already has one.
    env_path.parent.mkdir(parents=True, exist_ok=True)
    existing_env = parse_existing_env(env_path)

    # Preserve existing JWT secret if .env exists, otherwise generate new one
    jwt_secret = get_existing_jwt_secret(env_path)
    if jwt_secret:
        print_info("Preserving existing JWT secret key")
    else:
        jwt_secret = secrets.token_urlsafe(32)
        print_info("Generated new JWT secret key")

    # Preserve existing encryption key if .env exists, otherwise generate new one
    encryption_key = get_existing_encryption_key(env_path)
    if encryption_key:
        print_info("Preserving existing encryption key")
    else:
        encryption_key = base64.urlsafe_b64encode(os.urandom(32)).decode()
        print_info("Generated new encryption key for API credential storage")

    env_content = f"""# Zenith Grid Configuration
# Generated by setup wizard on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}

# =============================================================================
# JWT Authentication (Required)
# =============================================================================
JWT_SECRET_KEY={jwt_secret}
JWT_ALGORITHM=HS256
JWT_ACCESS_TOKEN_EXPIRE_MINUTES=30
JWT_REFRESH_TOKEN_EXPIRE_DAYS=7

# =============================================================================
# Encryption Key (for API credentials at rest)
# =============================================================================
ENCRYPTION_KEY={encryption_key}

# =============================================================================
# Database Configuration
# =============================================================================
DATABASE_URL={_absolute_sqlite_url(project_root, config.get('database_url', 'sqlite+aiosqlite:///./trading.db'))}

# =============================================================================
# Single-user mode (set automatically for the compiled binary distribution --
# a single-person local trading tool, not a multi-tenant service. Gates out
# friends/chat/games/account-sharing routers.)
# =============================================================================
SINGLE_USER_MODE={str(config.get('single_user_mode', False)).lower()}

# =============================================================================
# CORS Origins (comma-separated)
# =============================================================================
CORS_ORIGINS=http://localhost:3000,http://localhost:5173

# =============================================================================
# System AI Configuration (for coin categorization)
# This AI analyzes coins to categorize them (APPROVED, BORDERLINE, BLACKLISTED).
# News and YouTube are pulled directly from RSS feeds, not AI.
# Per-user AI trading bot keys are stored in the database via Settings.
# =============================================================================
"""

    # Add system AI provider
    provider = _env_config_value(config, existing_env, 'system_ai_provider', 'gemini')
    env_content += f"SYSTEM_AI_PROVIDER={provider}\n"

    anthropic_api_key = _env_config_value(config, existing_env, 'anthropic_api_key')
    if anthropic_api_key:
        env_content += f"ANTHROPIC_API_KEY={anthropic_api_key}\n"
    else:
        env_content += "# ANTHROPIC_API_KEY=\n"

    openai_api_key = _env_config_value(config, existing_env, 'openai_api_key')
    if openai_api_key:
        env_content += f"OPENAI_API_KEY={openai_api_key}\n"
    else:
        env_content += "# OPENAI_API_KEY=\n"

    gemini_api_key = _env_config_value(config, existing_env, 'gemini_api_key')
    if gemini_api_key:
        env_content += f"GEMINI_API_KEY={gemini_api_key}\n"
    else:
        env_content += "# GEMINI_API_KEY=\n"

    grok_api_key = _env_config_value(config, existing_env, 'grok_api_key')
    if grok_api_key:
        env_content += f"GROK_API_KEY={grok_api_key}\n"
    else:
        env_content += "# GROK_API_KEY=\n"

    env_content += """
# =============================================================================
# Email Delivery
# EMAIL_PROVIDER options: none, ses, smtp
# Use "none" for local-only installs without outbound email.
# =============================================================================
"""

    email_provider_default = 'none'
    if (
        existing_env.get('SES_ENABLED', '').lower() == 'true'
        and existing_env.get('SES_SENDER_EMAIL')
    ):
        email_provider_default = 'ses'
    email_provider = _env_config_value(config, existing_env, 'email_provider', email_provider_default)
    frontend_url = _env_config_value(config, existing_env, 'frontend_url', 'http://localhost:5173')
    email_from_email = _env_config_value(config, existing_env, 'email_from_email')
    email_from_name = _env_config_value(config, existing_env, 'email_from_name', 'ZenithGrid')

    env_content += f"EMAIL_PROVIDER={email_provider}\n"
    env_content += f"FRONTEND_URL={frontend_url}\n"
    env_content += f"EMAIL_FROM_NAME={email_from_name}\n"
    if email_from_email:
        env_content += f"EMAIL_FROM_EMAIL={email_from_email}\n"
    else:
        env_content += "# EMAIL_FROM_EMAIL=\n"

    if email_provider == 'smtp':
        env_content += f"SMTP_HOST={config.get('smtp_host', existing_env.get('SMTP_HOST', ''))}\n"
        env_content += f"SMTP_PORT={config.get('smtp_port', existing_env.get('SMTP_PORT', '587'))}\n"
        env_content += f"SMTP_USERNAME={config.get('smtp_username', existing_env.get('SMTP_USERNAME', ''))}\n"
        env_content += f"SMTP_PASSWORD={config.get('smtp_password', existing_env.get('SMTP_PASSWORD', ''))}\n"
        env_content += f"SMTP_USE_TLS={config.get('smtp_use_tls', existing_env.get('SMTP_USE_TLS', 'true'))}\n"
        env_content += f"SMTP_USE_SSL={config.get('smtp_use_ssl', existing_env.get('SMTP_USE_SSL', 'false'))}\n"
    else:
        env_content += "# SMTP_HOST=\n# SMTP_PORT=587\n# SMTP_USERNAME=\n# SMTP_PASSWORD=\n"
        env_content += "# SMTP_USE_TLS=true\n# SMTP_USE_SSL=false\n"

    ses_region = _env_config_value(config, existing_env, 'ses_region', 'us-east-1')
    ses_sender_email = _env_config_value(config, existing_env, 'ses_sender_email', email_from_email)
    ses_enabled = 'true' if email_provider == 'ses' else 'false'
    env_content += f"SES_REGION={ses_region}\n"
    env_content += f"SES_ENABLED={ses_enabled}\n"
    if ses_sender_email:
        env_content += f"SES_SENDER_EMAIL={ses_sender_email}\n"
    else:
        env_content += "# SES_SENDER_EMAIL=\n"

    env_content += """
# =============================================================================
# Application Settings
# =============================================================================
DEBUG=false
LOG_LEVEL=INFO

# =============================================================================
# Exchange Credentials (stored per-user in database, not here)
# Users configure their Coinbase API credentials in the Settings page after login.
# =============================================================================
"""

    try:
        with open(env_path, 'w') as f:
            f.write(env_content)
        print_success(".env file created")
        return True
    except Exception as e:
        print_error(f"Failed to create .env file: {e}")
        return False


def create_systemd_service(project_root, user):
    """Create systemd service files for Linux"""
    services_dir = project_root / 'deployment'
    services_dir.mkdir(exist_ok=True)

    backend_service = f"""[Unit]
Description=Zenith Grid Trading Bot Backend
After=network.target

[Service]
Type=simple
User={user}
WorkingDirectory={project_root}/backend
Environment="PATH={project_root}/backend/venv/bin"
ExecStart={project_root}/backend/venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8100
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""

    frontend_service = f"""[Unit]
Description=Zenith Grid Trading Bot Frontend
After=network.target

[Service]
Type=simple
User={user}
WorkingDirectory={project_root}/frontend
ExecStart=/usr/bin/npm run dev -- --host 0.0.0.0
Restart=always
RestartSec=10
Environment=NODE_ENV=development

[Install]
WantedBy=multi-user.target
"""

    try:
        backend_path = services_dir / 'zenith-backend.service'
        frontend_path = services_dir / 'zenith-frontend.service'

        with open(backend_path, 'w') as f:
            f.write(backend_service)

        with open(frontend_path, 'w') as f:
            f.write(frontend_service)

        print_success("Systemd service files created in deployment/")
        print_info("To install services, run:")
        print(f"  sudo cp {backend_path} /etc/systemd/system/")
        print(f"  sudo cp {frontend_path} /etc/systemd/system/")
        print("  sudo systemctl daemon-reload")
        print("  sudo systemctl enable zenith-backend zenith-frontend")
        print("  sudo systemctl start zenith-backend zenith-frontend")
        return True

    except Exception as e:
        print_error(f"Failed to create systemd service files: {e}")
        return False


def create_launchd_plist(project_root, user):
    """Create launchd plist files for macOS"""
    plist_dir = project_root / 'deployment'
    plist_dir.mkdir(exist_ok=True)

    npm_path = get_npm_path()
    if not npm_path:
        print_error("npm not found — install Node.js before creating the frontend LaunchAgent")
        return False
    # Deliberately NOT .resolve()'d: `node`/version managers (nvm, hermes, etc.)
    # commonly put a `node` shim in the same directory as the `npm` shim, but
    # npm's own resolved symlink target (e.g. .../lib/node_modules/npm/bin/)
    # does not contain `node` at all. launchd needs both on PATH.
    npm_dir = str(Path(npm_path).parent)

    # git is optional here — app/routers/system_router.py's get_git_version()
    # already falls back to "dev" if the bare `git` subprocess call fails, so a
    # missing git shouldn't block creating the backend LaunchAgent. But when
    # it IS present, launchd's default minimal PATH won't reliably include it
    # (e.g. a Homebrew/asdf/mise-only git install), so surface its directory
    # the same way we do for npm/node above.
    git_path = get_git_path()
    backend_path_entries = [p for p in (
        str(Path(git_path).parent) if git_path else None,
        "/usr/bin", "/bin", "/usr/sbin", "/sbin",
    ) if p]
    backend_path = ":".join(backend_path_entries)

    backend_plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.zenithgrid.backend</string>
    <key>ProgramArguments</key>
    <array>
        <string>{project_root}/backend/venv/bin/uvicorn</string>
        <string>app.main:app</string>
        <string>--host</string>
        <string>0.0.0.0</string>
        <string>--port</string>
        <string>8100</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{project_root}/backend</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>{backend_path}</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/zenith-backend.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/zenith-backend.error.log</string>
</dict>
</plist>
"""

    frontend_plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.zenithgrid.frontend</string>
    <key>ProgramArguments</key>
    <array>
        <string>{npm_path}</string>
        <string>run</string>
        <string>dev</string>
        <string>--</string>
        <string>--host</string>
        <string>0.0.0.0</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{project_root}/frontend</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>{npm_dir}:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/zenith-frontend.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/zenith-frontend.error.log</string>
</dict>
</plist>
"""

    try:
        backend_path = plist_dir / 'com.zenithgrid.backend.plist'
        frontend_path = plist_dir / 'com.zenithgrid.frontend.plist'

        with open(backend_path, 'w') as f:
            f.write(backend_plist)

        with open(frontend_path, 'w') as f:
            f.write(frontend_plist)

        print_success("LaunchAgent plist files created in deployment/")
        print_info("To install services, run:")
        print(f"  cp {backend_path} ~/Library/LaunchAgents/")
        print(f"  cp {frontend_path} ~/Library/LaunchAgents/")
        print("  launchctl load ~/Library/LaunchAgents/com.zenithgrid.backend.plist")
        print("  launchctl load ~/Library/LaunchAgents/com.zenithgrid.frontend.plist")
        return True

    except Exception as e:
        print_error(f"Failed to create launchd plist files: {e}")
        return False


def install_launchd_services(project_root, install_db_cleanup=False, load_now=True, check_ports=True):
    """Install generated macOS LaunchAgents and optionally load them."""
    if check_ports and load_now and not ensure_runtime_ports_available(interactive=False):
        print_error("Ports 8100/5173 are in use. Stop the conflicting processes before loading LaunchAgents.")
        return False

    plist_dir = project_root / 'deployment'
    launch_agents_dir = Path.home() / 'Library' / 'LaunchAgents'
    backend_plist = plist_dir / 'com.zenithgrid.backend.plist'
    frontend_plist = plist_dir / 'com.zenithgrid.frontend.plist'
    cleanup_plist = plist_dir / 'com.zenithgrid.db-cleanup.plist'

    try:
        launch_agents_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(backend_plist, launch_agents_dir / backend_plist.name)
        shutil.copy(frontend_plist, launch_agents_dir / frontend_plist.name)
        if install_db_cleanup and cleanup_plist.exists():
            shutil.copy(cleanup_plist, launch_agents_dir / cleanup_plist.name)
        print_success("Plist files copied to ~/Library/LaunchAgents/")

        if load_now:
            for plist_name in (backend_plist.name, frontend_plist.name):
                plist_path = str(launch_agents_dir / plist_name)
                subprocess.run(['launchctl', 'unload', plist_path], capture_output=True, check=False)
                subprocess.run(['launchctl', 'load', plist_path], check=True)
            if install_db_cleanup and cleanup_plist.exists():
                cleanup_path = str(launch_agents_dir / cleanup_plist.name)
                subprocess.run(['launchctl', 'unload', cleanup_path], capture_output=True, check=False)
                subprocess.run(['launchctl', 'load', cleanup_path], check=True)
            print_success("LaunchAgents loaded")
        return True
    except Exception as e:
        print_error(f"Failed to install LaunchAgents: {e}")
        return False


def install_systemd_services(project_root, install_db_cleanup=False, enable_now=True, start_now=True, check_ports=True):
    """Install generated Linux systemd services and optionally enable/start them."""
    if check_ports and start_now and not ensure_runtime_ports_available(interactive=False):
        print_error("Ports 8100/5173 are in use. Stop the conflicting processes before starting systemd services.")
        return False

    services_dir = project_root / 'deployment'
    try:
        subprocess.run(
            ['sudo', 'cp', str(services_dir / 'zenith-backend.service'), '/etc/systemd/system/'],
            check=True,
        )
        subprocess.run(
            ['sudo', 'cp', str(services_dir / 'zenith-frontend.service'), '/etc/systemd/system/'],
            check=True,
        )
        if install_db_cleanup:
            subprocess.run(
                ['sudo', 'cp', str(services_dir / 'zenith-db-cleanup.service'), '/etc/systemd/system/'],
                check=True,
            )
            subprocess.run(
                ['sudo', 'cp', str(services_dir / 'zenith-db-cleanup.timer'), '/etc/systemd/system/'],
                check=True,
            )

        subprocess.run(['sudo', 'systemctl', 'daemon-reload'], check=True)
        print_success("Systemd service files installed")

        if enable_now:
            subprocess.run(['sudo', 'systemctl', 'enable', 'zenith-backend', 'zenith-frontend'], check=True)
            if install_db_cleanup:
                subprocess.run(['sudo', 'systemctl', 'enable', 'zenith-db-cleanup.timer'], check=True)
            print_success("Systemd services enabled")

        if start_now:
            subprocess.run(['sudo', 'systemctl', 'start', 'zenith-backend', 'zenith-frontend'], check=True)
            if install_db_cleanup:
                subprocess.run(['sudo', 'systemctl', 'start', 'zenith-db-cleanup.timer'], check=True)
            print_success("Systemd services started")
        return True
    except subprocess.CalledProcessError as e:
        print_error(f"Failed to install/start systemd services: {e}")
        return False


def create_launchd_plist_binary(project_root, zenithgrid_bin, user):
    """Create a launchd plist for a compiled binary distribution.

    Unlike create_launchd_plist() (separate venv+uvicorn backend / npm
    frontend plists for a git-clone install), a binary distribution has one
    process -- the zenithgrid executable itself -- serving both the API and
    the embedded frontend, so there's nothing to point at except the binary.
    """
    plist_dir = project_root / 'deployment'
    plist_dir.mkdir(exist_ok=True)

    backend_plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.zenithgrid.backend</string>
    <key>ProgramArguments</key>
    <array>
        <string>{zenithgrid_bin}</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{project_root}/backend</string>
    <key>RunAtLoad</key>
    <true/>
    <key>KeepAlive</key>
    <true/>
    <key>StandardOutPath</key>
    <string>/tmp/zenith-backend.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/zenith-backend.error.log</string>
</dict>
</plist>
"""
    try:
        backend_path = plist_dir / 'com.zenithgrid.backend.plist'
        with open(backend_path, 'w') as f:
            f.write(backend_plist)
        print_success("LaunchAgent plist file created in deployment/")
        return True
    except Exception as e:
        print_error(f"Failed to create launchd plist file: {e}")
        return False


def install_launchd_services_binary(project_root, load_now=True, check_ports=True):
    """Install the generated binary-mode LaunchAgent and optionally load it.

    Only port 8100 matters here -- a binary distribution has no separate
    frontend dev server on 5173."""
    if check_ports and load_now and port_is_listening(8100):
        print_error("Port 8100 is in use. Stop the conflicting process before loading the LaunchAgent.")
        return False

    plist_dir = project_root / 'deployment'
    launch_agents_dir = Path.home() / 'Library' / 'LaunchAgents'
    backend_plist = plist_dir / 'com.zenithgrid.backend.plist'

    try:
        launch_agents_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(backend_plist, launch_agents_dir / backend_plist.name)
        print_success("Plist file copied to ~/Library/LaunchAgents/")

        if load_now:
            plist_path = str(launch_agents_dir / backend_plist.name)
            subprocess.run(['launchctl', 'unload', plist_path], capture_output=True, check=False)
            subprocess.run(['launchctl', 'load', plist_path], check=True)
            print_success("LaunchAgent loaded")
        return True
    except Exception as e:
        print_error(f"Failed to install LaunchAgent: {e}")
        return False


def create_systemd_service_binary(project_root, zenithgrid_bin, user):
    """Create a systemd unit for a compiled binary distribution -- one
    process (the zenithgrid executable) instead of separate venv/uvicorn
    backend and npm frontend services."""
    services_dir = project_root / 'deployment'
    services_dir.mkdir(exist_ok=True)

    backend_service = f"""[Unit]
Description=ZenithGrid
After=network.target

[Service]
Type=simple
User={user}
WorkingDirectory={project_root}/backend
ExecStart={zenithgrid_bin}
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""
    try:
        backend_path = services_dir / 'zenithgrid-app.service'
        with open(backend_path, 'w') as f:
            f.write(backend_service)
        print_success("Systemd service file created in deployment/")
        return True
    except Exception as e:
        print_error(f"Failed to create systemd service file: {e}")
        return False


def install_systemd_services_binary(project_root, enable_now=True, start_now=True, check_ports=True):
    """Install/enable/start the generated binary-mode systemd unit. Only
    port 8100 matters -- no separate frontend dev server in binary mode."""
    if check_ports and start_now and port_is_listening(8100):
        print_error("Port 8100 is in use. Stop the conflicting process before starting the systemd service.")
        return False

    services_dir = project_root / 'deployment'
    try:
        subprocess.run(
            ['sudo', 'cp', str(services_dir / 'zenithgrid-app.service'), '/etc/systemd/system/'],
            check=True,
        )
        subprocess.run(['sudo', 'systemctl', 'daemon-reload'], check=True)
        print_success("Systemd service file installed")

        if enable_now:
            subprocess.run(['sudo', 'systemctl', 'enable', 'zenithgrid-app'], check=True)
            print_success("Systemd service enabled")

        if start_now:
            subprocess.run(['sudo', 'systemctl', 'start', 'zenithgrid-app'], check=True)
            print_success("Systemd service started")
        return True
    except subprocess.CalledProcessError as e:
        print_error(f"Failed to install/start systemd service: {e}")
        return False


WINDOWS_TASK_NAMES = {"backend": "ZenithGridBackend", "frontend": "ZenithGridFrontend"}
WINDOWS_SERVICE_NAMES = {"backend": "ZenithGridBackendSvc", "frontend": "ZenithGridFrontendSvc"}


def _svc_run(argv, **kwargs):
    """Thin subprocess seam for service management (mocked in tests)."""
    return subprocess.run(argv, capture_output=True, text=True, **kwargs)


def _launchd_plist_path(label):
    return Path.home() / 'Library' / 'LaunchAgents' / f'{label}.plist'


def service_status(project_root):
    """Read-only service state, no sudo. Returns
    {service: {'installed': bool, 'running': bool, 'enabled': bool}}."""
    result = {}
    system = platform.system().lower()
    if system == 'darwin':
        for svc, label in (('backend', 'com.zenithgrid.backend'),
                           ('frontend', 'com.zenithgrid.frontend')):
            installed = _launchd_plist_path(label).exists()
            running = False
            if installed:
                try:
                    proc = _svc_run(['launchctl', 'list', label])
                    running = proc.returncode == 0
                except Exception:
                    running = False
            result[svc] = {'installed': installed, 'running': running,
                           'enabled': installed}
    elif system == 'linux':
        for svc, unit in (('backend', 'zenith-backend'),
                          ('frontend', 'zenith-frontend')):
            installed = ((project_root / 'deployment' / f'{unit}.service').exists()
                         or Path(f'/etc/systemd/system/{unit}.service').exists())
            enabled = running = False
            try:
                enabled = _svc_run(['systemctl', 'is-enabled', unit]).returncode == 0
            except Exception:
                pass
            try:
                running = (_svc_run(['systemctl', 'is-active', unit]).stdout.strip()
                           == 'active')
            except Exception:
                pass
            result[svc] = {'installed': installed, 'running': running,
                           'enabled': enabled}
    elif system == 'windows':
        for svc in ('backend', 'frontend'):
            task = WINDOWS_TASK_NAMES[svc]
            svc_name = WINDOWS_SERVICE_NAMES[svc]
            installed = task_exists = service_exists = False
            running = enabled = False
            try:
                task_exists = _svc_run(['schtasks', '/query', '/tn', task]).returncode == 0
            except Exception:
                pass
            try:
                out = _svc_run(['schtasks', '/query', '/tn', task, '/v', '/fo', 'CSV']).stdout
                task_exists = task_exists or 'SUCCESS' in out or task in out
                running = '"Running"' in out
                enabled = '"Disabled"' not in out
            except Exception:
                pass
            try:
                out = _svc_run(['sc', 'query', svc_name]).stdout
                service_exists = 'FAILED' not in out and svc_name in out
                running = running or 'RUNNING' in out
            except Exception:
                pass
            installed = task_exists or service_exists
            result[svc] = {'installed': installed, 'running': running,
                           'enabled': enabled and installed}
    else:
        result = {svc: {'installed': False, 'running': False, 'enabled': False}
                  for svc in ('backend', 'frontend')}
    return result


def service_action(project_root, service, action):
    """enable/disable/start/stop a backend|frontend service. Best-effort per
    platform; returns True on success. Stopping a macOS KeepAlive job unloads
    it until next login (a plain `stop` would respawn immediately)."""
    if service not in ('backend', 'frontend'):
        print_error(f"Unknown service: {service}")
        return False
    if action not in ('enable', 'disable', 'start', 'stop'):
        print_error(f"Unknown action: {action}")
        return False
    system = platform.system().lower()
    try:
        if system == 'darwin':
            label = f'com.zenithgrid.{service}'
            plist = _launchd_plist_path(label)
            deployed = project_root / 'deployment' / f'{label}.plist'
            if action == 'enable':
                src = plist if plist.exists() else deployed
                if not Path(src).exists():
                    print_error(f"No plist found for {service}")
                    return False
                return _svc_run(['launchctl', 'load', '-w', str(plist)]).returncode == 0
            if action == 'disable':
                return _svc_run(['launchctl', 'unload', '-w', str(plist)]).returncode == 0
            if action == 'start':
                if _svc_run(['launchctl', 'list', label]).returncode != 0:
                    if _svc_run(['launchctl', 'load', str(plist)]).returncode != 0:
                        return False
                return _svc_run(['launchctl', 'start', label]).returncode == 0
            return _svc_run(['launchctl', 'unload', str(plist)]).returncode == 0
        if system == 'linux':
            unit = f'zenith-{service}'
            return _svc_run(['sudo', 'systemctl', action, unit]).returncode == 0
        if system == 'windows':
            task = WINDOWS_TASK_NAMES[service]
            svc_name = WINDOWS_SERVICE_NAMES[service]
            if action == 'enable':
                ok_task = _svc_run(['schtasks', '/change', '/tn', task, '/enable']).returncode == 0
                ok_svc = _svc_run(['sc', 'config', svc_name, 'start=', 'auto']).returncode == 0
                return ok_task or ok_svc
            if action == 'disable':
                ok_task = _svc_run(['schtasks', '/change', '/tn', task, '/disable']).returncode == 0
                ok_svc = _svc_run(['sc', 'config', svc_name, 'start=', 'demand']).returncode == 0
                return ok_task or ok_svc
            if action == 'start':
                if _svc_run(['sc', 'start', svc_name]).returncode == 0:
                    return True
                return _svc_run(['schtasks', '/run', '/tn', task]).returncode == 0
            if _svc_run(['sc', 'stop', svc_name]).returncode == 0:
                return True
            return _svc_run(['schtasks', '/end', '/tn', task]).returncode == 0
        print_error(f"Service management is not supported on {system}")
        return False
    except Exception as e:
        print_error(f"Service {action} failed for {service}: {e}")
        return False


def create_windows_task_scheduler(project_root):
    """Create per-user Task Scheduler entries (no admin needed) that start
    the backend API and the frontend dev server at logon."""
    backend_cmd = (f'"{project_root}\\backend\\venv\\Scripts\\python.exe" -m uvicorn '
                   f'app.main:app --host 127.0.0.1 --port 8100')
    frontend_cmd = '"cmd.exe" /c "cd /d {} && npm run dev"'.format(project_root / 'frontend')
    tasks = (
        (WINDOWS_TASK_NAMES['backend'], backend_cmd, str(project_root / 'backend')),
        (WINDOWS_TASK_NAMES['frontend'], frontend_cmd, str(project_root / 'frontend')),
    )
    try:
        for name, cmd, cwd in tasks:
            result = _svc_run(['schtasks', '/create', '/tn', name, '/tr', cmd,
                               '/sc', 'ONLOGON', '/rl', 'LIMITED', '/f'])
            if result.returncode != 0:
                print_error(f"Could not create scheduled task {name}: {result.stderr}")
                return False
            print_success(f"Scheduled task created: {name} (runs at logon)")
        return True
    except Exception as e:
        print_error(f"Failed to create scheduled tasks: {e}")
        return False


def delete_windows_tasks():
    """Remove the Task Scheduler entries created above."""
    ok = True
    for name in WINDOWS_TASK_NAMES.values():
        try:
            result = _svc_run(['schtasks', '/delete', '/tn', name, '/f'])
            ok = ok and result.returncode == 0
        except Exception as e:
            print_error(f"Failed to delete scheduled task {name}: {e}")
            ok = False
    return ok


def create_windows_service(project_root):
    """Install real Windows Services (needs admin). Uses pywin32 (installed
    into the project venv) plus a small wrapper script; `sc.exe` registers
    one service per role. Prefer Task Scheduler for single-user machines."""
    venv_python = get_venv_python(project_root)
    try:
        result = _svc_run([str(venv_python), '-m', 'pip', 'install', 'pywin32'])
        if result.returncode != 0:
            print_error("Could not install pywin32 into the project venv "
                        "(required for Windows services).")
            return False
    except Exception as e:
        print_error(f"Could not install pywin32: {e}")
        return False

    wrapper = project_root / 'deployment' / 'zenithgrid_service.py'
    try:
        wrapper.write_text(
            '"""Windows Service wrapper: runs uvicorn (backend) or npm (frontend).\n'
            'Installed by setup.py create_windows_service; managed via sc.exe.\n'
            'Usage is via the service binary path, not by hand.\n'
            '"""\n'
            'import subprocess\n'
            'import sys\n'
            'import win32serviceutil\n'
            'import win32service\n'
            'import win32event\n'
            '\n'
            'COMMANDS = {\n'
            f'    "backend": [r"{project_root}\\backend\\venv\\Scripts\\python.exe", "-m",\n'
            '                "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8100"],\n'
            '    "frontend": ["cmd.exe", "/c", "npm run dev"],\n'
            '}\n'
            'WORKDIRS = {\n'
            f'    "backend": r"{project_root}\\backend",\n'
            f'    "frontend": r"{project_root}\\frontend",\n'
            '}\n'
            '\n'
            'ROLE = sys.argv[-1].lstrip("-") if len(sys.argv) > 1 else "backend"\n'
            'ROLE = ROLE if ROLE in COMMANDS else "backend"\n'
            '\n'
            '\n'
            'class ZenithGridService(win32serviceutil.ServiceFramework):\n'
            '    _svc_name_ = "ZenithGridSvc"\n'
            '    _svc_display_name_ = "ZenithGrid"\n'
            '\n'
            '    def SvcDoRun(self):\n'
            '        proc = subprocess.Popen(COMMANDS[ROLE], cwd=WORKDIRS[ROLE])\n'
            '        win32event.WaitForSingleObject(self.hWaitStop, win32service.INFINITE)\n'
            '        proc.terminate()\n'
            '\n'
            '\n'
            'if __name__ == "__main__":\n'
            '    win32serviceutil.HandleCommandLine(ZenithGridService)\n',
        )
    except Exception as e:
        print_error(f"Could not write service wrapper: {e}")
        return False

    try:
        for svc, short in (('backend', 'Backend'), ('frontend', 'Frontend')):
            name = WINDOWS_SERVICE_NAMES[svc]
            binpath = (f'{venv_python} "{wrapper}" --{svc}')
            result = _svc_run(['sc', 'create', name, f'binPath= {binpath}',
                               'start=', 'demand'])
            if result.returncode != 0:
                print_error(f"Could not create Windows service {name}: {result.stderr}")
                return False
            print_success(f"Windows service created: {name}")
        print_info("Start with: sc start ZenithGridBackendSvc (admin shell), "
                   "or enable auto-start via the installer.")
        return True
    except Exception as e:
        print_error(f"Failed to create Windows services: {e}")
        return False


def delete_windows_services():
    """Remove the Windows services created above (admin shell required)."""
    ok = True
    for name in WINDOWS_SERVICE_NAMES.values():
        try:
            _svc_run(['sc', 'stop', name])
            result = _svc_run(['sc', 'delete', name])
            ok = ok and result.returncode == 0
        except Exception as e:
            print_error(f"Failed to delete Windows service {name}: {e}")
            ok = False
    return ok


def create_db_cleanup_systemd(project_root, user):
    """Create systemd service and timer for daily database cleanup (Linux)"""
    services_dir = project_root / 'deployment'
    services_dir.mkdir(exist_ok=True)

    cleanup_service = f"""[Unit]
Description=Zenith Grid Database Cleanup
After=network.target

[Service]
Type=oneshot
User={user}
WorkingDirectory={project_root}/backend
ExecStart={project_root}/backend/venv/bin/python {project_root}/backend/maintenance/cleanup_database.py

[Install]
WantedBy=multi-user.target
"""

    cleanup_timer = """[Unit]
Description=Run Zenith Grid database cleanup daily at 3 AM

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true

[Install]
WantedBy=timers.target
"""

    try:
        service_path = services_dir / 'zenith-db-cleanup.service'
        timer_path = services_dir / 'zenith-db-cleanup.timer'

        with open(service_path, 'w') as f:
            f.write(cleanup_service)

        with open(timer_path, 'w') as f:
            f.write(cleanup_timer)

        print_success("Database cleanup systemd files created in deployment/")
        print_info("To install, run:")
        print(f"  sudo cp {service_path} /etc/systemd/system/")
        print(f"  sudo cp {timer_path} /etc/systemd/system/")
        print("  sudo systemctl daemon-reload")
        print("  sudo systemctl enable zenith-db-cleanup.timer")
        print("  sudo systemctl start zenith-db-cleanup.timer")
        return True

    except Exception as e:
        print_error(f"Failed to create database cleanup systemd files: {e}")
        return False


def create_db_cleanup_launchd(project_root, user):
    """Create launchd plist for daily database cleanup (macOS)"""
    plist_dir = project_root / 'deployment'
    plist_dir.mkdir(exist_ok=True)

    # Run daily at 3 AM
    cleanup_plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.zenithgrid.db-cleanup</string>
    <key>ProgramArguments</key>
    <array>
        <string>{project_root}/backend/venv/bin/python</string>
        <string>{project_root}/backend/maintenance/cleanup_database.py</string>
    </array>
    <key>WorkingDirectory</key>
    <string>{project_root}/backend</string>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>3</integer>
        <key>Minute</key>
        <integer>0</integer>
    </dict>
    <key>StandardOutPath</key>
    <string>/tmp/zenith-db-cleanup.log</string>
    <key>StandardErrorPath</key>
    <string>/tmp/zenith-db-cleanup.error.log</string>
</dict>
</plist>
"""

    try:
        cleanup_path = plist_dir / 'com.zenithgrid.db-cleanup.plist'

        with open(cleanup_path, 'w') as f:
            f.write(cleanup_plist)

        print_success("Database cleanup launchd plist created in deployment/")
        print_info("To install, run:")
        print(f"  cp {cleanup_path} ~/Library/LaunchAgents/")
        print("  launchctl load ~/Library/LaunchAgents/com.zenithgrid.db-cleanup.plist")
        return True

    except Exception as e:
        print_error(f"Failed to create database cleanup launchd plist: {e}")
        return False


def start_services_manually(project_root):
    """Start backend and frontend services manually"""
    if not ensure_runtime_ports_available(interactive=True):
        print_error("Cannot start services until ports 8100 and 5173 are available.")
        return False

    print_info("Starting services...")

    # Start backend
    backend_dir = project_root / 'backend'
    venv_python = get_venv_python(project_root)

    print_info("Starting backend server...")
    backend_proc = subprocess.Popen(
        [str(venv_python), '-m', 'uvicorn', 'app.main:app', '--host', '0.0.0.0', '--port', '8100'],
        cwd=str(backend_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )

    # Start frontend
    frontend_dir = project_root / 'frontend'

    print_info("Starting frontend server...")
    frontend_proc = subprocess.Popen(
        ['npm', 'run', 'dev', '--', '--host', '0.0.0.0'],
        cwd=str(frontend_dir),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL
    )

    # Wait a moment for services to start
    import time
    time.sleep(3)

    # Check if processes are running
    if backend_proc.poll() is None:
        print_success("Backend server started (PID: {})".format(backend_proc.pid))
    else:
        print_warning("Backend server may have failed to start")

    if frontend_proc.poll() is None:
        print_success("Frontend server started (PID: {})".format(frontend_proc.pid))
    else:
        print_warning("Frontend server may have failed to start")

    return True


def run_setup():
    """Main setup wizard"""
    # Check Python version FIRST - may re-execute with Python 3.11
    # This must happen before any user interaction to avoid double prompts
    if not check_python_version():
        return False

    print_header("Zenith Grid Setup Wizard")

    project_root = get_project_root()
    os_type = detect_os()
    current_user = os.getenv('USER', 'user')

    print(f"Project directory: {project_root}")
    print(f"Detected OS: {os_type.capitalize()}")
    print(f"Current user: {current_user}")
    print()

    # Check if this looks like a re-run (existing installation)
    db_path = project_root / 'backend' / 'trading.db'
    env_path = project_root / 'backend' / '.env'
    venv_path = project_root / 'backend' / 'venv'

    if db_path.exists() and env_path.exists() and venv_path.exists():
        print_warning("⚠️  Existing installation detected!")
        print()
        print_info("This appears to be an existing Zenith Grid installation.")
        print_info("Running setup again is safe and will:")
        print_info("  ✓ Preserve your database and existing data")
        print_info("  ✓ Preserve your JWT secret (sessions stay valid)")
        print_info("  ✓ Update dependencies if needed")
        print_info("  ✓ Skip steps that are already complete")
        print()
        print_info("If you just need to:")
        print_info("  • Update to latest version → Use: python3 update.py")
        print_info("  • Install/update services → Use: python3 setup.py --services-only")
        print_info("  • Start fresh → Use: python3 setup.py --cleanup (then re-run setup)")
        print()

        if not prompt_yes_no("Continue with setup anyway?", default='yes'):
            print_info("Setup cancelled. No changes made.")
            return False
        print()

    # Require license acceptance before proceeding
    if not display_license_and_get_acceptance(project_root):
        return False

    # Show what setup will do
    print_header("What This Setup Will Do")
    print()
    print("  This wizard will configure Zenith Grid for first-time use.")
    print("  The following steps will be performed:")
    print()
    print("  Prerequisites:")
    print("     - Python 3.10+ (required)")
    print("     - Node.js 18+ (required for frontend, https://nodejs.org/)")
    print()
    print("  1. Python Environment")
    print("     - Create a Python virtual environment (backend/venv)")
    print("     - Install Python dependencies from requirements.txt")
    print()
    print("  2. Frontend Dependencies")
    print("     - Install Node.js packages (npm install)")
    print("     - Skipped if Node.js not installed")
    print()
    print("  3. Database Initialization")
    print("     - Choose database backend (SQLite or PostgreSQL)")
    print("     - Set up required tables")
    print()
    print("  4. Environment Configuration")
    print("     - Generate .env file with JWT secrets")
    print("     - Optionally configure AI provider for coin categorization")
    print()
    print("  5. Admin User Creation")
    print("     - Create your initial admin account")
    print("     - Admins can create additional users via API")
    print()
    print("  6. System Services (Optional)")
    print("     - Install systemd/launchd services for auto-start")
    print()

    if not prompt_yes_no("Proceed with setup?", default='yes'):
        print()
        print_info("Setup cancelled.")
        return False

    print()

    # Step 1: Python Virtual Environment & Dependencies
    print_step(1, "Python Environment Setup")

    # Auto-create venv if it doesn't exist
    if not check_venv_exists(project_root):
        print_info("Virtual environment not found. Creating...")
        if not create_venv(project_root):
            print_error("Failed to create virtual environment. Exiting.")
            return False
    else:
        print_success("Virtual environment exists")

    # Check and install missing Python dependencies automatically
    missing_packages = get_missing_packages(project_root)
    if missing_packages:
        print_info(f"Found {len(missing_packages)} missing Python packages")
        if not install_dependencies(project_root):
            print_warning("Some dependencies failed to install")
            if not prompt_yes_no("Continue anyway?", default='no'):
                return False
    else:
        print_success("All Python dependencies installed")

    # Step 2: Frontend Dependencies
    print_step(2, "Frontend Dependencies")

    # Check for git (needed for version display in frontend)
    if check_git_installed():
        print_success("Git is installed")
    else:
        print_warning("git not found. Version display in frontend will show 'dev'.")
        print_info("Install git for proper version display: https://git-scm.com/downloads")

    if check_npm_installed():
        # Auto-install if node_modules doesn't exist
        if not check_node_modules_exists(project_root):
            print_info("Frontend dependencies not found. Installing...")
            if not install_frontend_dependencies(project_root):
                print_warning("Frontend dependencies failed to install")
        else:
            print_success("Frontend dependencies already installed")
    else:
        print_warning("npm not found")

        # On macOS, offer to install via Homebrew
        if os_type == 'darwin':
            brew_path = get_brew_path()
            if brew_path:
                print()
                if prompt_yes_no("Install Node.js/npm via Homebrew?", default='yes'):
                    try:
                        result = run_with_spinner(
                            [brew_path, 'install', 'node'],
                            "Installing Node.js and npm (this may take a few minutes)",
                            success_msg="Node.js and npm installed!",
                            error_msg="Failed to install Node.js/npm"
                        )
                        if result.returncode == 0 and check_npm_installed():
                            print_success("npm is now available")
                            # Try to install frontend dependencies
                            if not check_node_modules_exists(project_root):
                                print_info("Installing frontend dependencies...")
                                install_frontend_dependencies(project_root)
                        else:
                            print_warning("npm installation may require restarting your terminal")
                            print_info("After restarting terminal, run: python3.11 setup.py")
                    except Exception as e:
                        print_error(f"Failed to install npm: {e}")
                        print_info("Try manually: brew install node")
                else:
                    print_info("To install manually: brew install node")
            else:
                print_warning(
                    "Homebrew not found. Install Homebrew first "
                    "to use automated installation."
                )
                brew_install_msg = (
                    'Install Homebrew: /bin/bash -c '
                    '"$(curl -fsSL https://raw.githubusercontent.com'
                    '/Homebrew/install/HEAD/install.sh)"'
                )
                print_info(brew_install_msg)
                print_info(
                    "Or download Node.js directly from: "
                    "https://nodejs.org/"
                )
        else:
            print_info("Please install Node.js to run the frontend.")
            print_info("Download from: https://nodejs.org/")

    # Redis is required at backend startup for rate limits, WebSocket fan-out,
    # and the trading-leader lease. Make setup own it instead of leaving the
    # first app start to fail.
    print_step("2b", "Redis Runtime")
    if not ensure_redis_available():
        print_warning("Redis is not available; the backend will not start until Redis is installed and running.")
        if not prompt_yes_no("Continue setup anyway?", default='no'):
            return False

    # Step 3: Database Backend Selection & Initialization
    print_step(3, "Database Initialization")

    db_config = prompt_for_database_backend()
    is_pg = db_config.get('db_backend') == 'postgres'
    db_path = project_root / 'backend' / 'trading.db'

    if is_pg:
        print_info("Using PostgreSQL backend...")
        if not initialize_database(project_root, db_config):
            return False
    elif db_path.exists():
        print_warning(f"Database already exists at {db_path}")
        if prompt_yes_no("Reinitialize database? (This will NOT delete existing data)", default='no'):
            initialize_database(project_root, db_config)
    else:
        print_info("Creating new database...")
        if not initialize_database(project_root, db_config):
            return False

    # Step 4: Environment Configuration
    print_step(4, "Environment Configuration")
    env_path = project_root / 'backend' / '.env'

    # Parse existing .env values if file exists
    existing_env = parse_existing_env(env_path)

    config = dict(db_config)  # carry database_url into env generation

    if env_path.exists():
        print_warning(".env file already exists")
        if not prompt_yes_no("Review/update .env configuration?", default='no'):
            print_info("Keeping existing .env file")
        else:
            # Backup existing
            backup_path = env_path.with_suffix('.env.backup')
            shutil.copy(env_path, backup_path)
            print_success(f"Backed up existing .env to {backup_path}")

            print()
            print_header("System AI Configuration")
            print_info("IMPORTANT: System AI provides coin safety filtering for ALL bots.")
            print_info("The system analyzes all coins weekly and categorizes them as:")
            print_info("  - APPROVED, BORDERLINE, QUESTIONABLE, MEME, or BLACKLISTED")
            print_info("")
            print_info("WITHOUT coin categorization, bots will trade ANY coin including")
            print_info("scams, meme coins, and risky projects. This is a critical safety feature.")
            print_info("")
            print_info("This system-wide key is NOT used for user AI trading bots.")
            print_info("Each user must configure their own AI API keys in Settings")
            print_info("to use AI-powered trading strategies.")
            print_info("")
            print_info("STRONGLY RECOMMENDED: Configure at least one provider.")
            print()

            if prompt_yes_no("Configure a system AI provider for coin categorization?", default='yes'):
                config = prompt_for_ai_provider(config, existing_env)
            else:
                print_warning("Skipping system AI - coin categorization will not run.")
                print_warning("WARNING: Bots will be able to trade ALL coins without safety filtering!")

            generate_env_file(project_root, config)
    else:
        print()
        print_header("System AI Configuration")
        print_info("IMPORTANT: System AI provides coin safety filtering for ALL bots.")
        print_info("The system analyzes all coins weekly and categorizes them as:")
        print_info("  - APPROVED, BORDERLINE, QUESTIONABLE, MEME, or BLACKLISTED")
        print_info("")
        print_info("WITHOUT coin categorization, bots will trade ANY coin including")
        print_info("scams, meme coins, and risky projects. This is a critical safety feature.")
        print_info("")
        print_info("This system-wide key is NOT used for user AI trading bots.")
        print_info("Each user must configure their own AI API keys in Settings")
        print_info("to use AI-powered trading strategies.")
        print_info("")
        print_info("STRONGLY RECOMMENDED: Configure at least one provider.")
        print()

        if prompt_yes_no("Configure a system AI provider for coin categorization?", default='yes'):
            config = prompt_for_ai_provider(config, existing_env)
        else:
            print_warning("Skipping system AI - coin categorization will not run.")
            print_warning("WARNING: Bots will be able to trade ALL coins without safety filtering!")

        generate_env_file(project_root, config)

    # Step 5: Create Admin User
    print_step(5, "Create Admin User")

    # Check if any users exist and get existing admin
    conn = sqlite3.connect(str(db_path))
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM users")
    user_count = cursor.fetchone()[0]
    conn.close()

    existing_email, existing_display_name = get_existing_admin_user(project_root)

    create_user = False
    user_id = None
    if user_count > 0:
        print_info(f"{user_count} user(s) already exist in database")
        if existing_email:
            display_suffix = (
                f" ({existing_display_name})"
                if existing_display_name else ""
            )
            print_info(f"Admin user: {existing_email}{display_suffix}")
        if prompt_yes_no("Create another admin user?", default='no'):
            create_user = True
        else:
            print_info("Skipping user creation")
            user_id = get_existing_admin_user_id(project_root)
    else:
        print_info("No users found. Creating initial admin user...")
        create_user = True

    if create_user:
        print()
        # Offer existing email as default
        while True:
            if existing_email:
                email = prompt_input("Admin email address", default=existing_email)
            else:
                email = prompt_input("Admin email address")
            if validate_email(email):
                break
            print_error("Invalid email format. Please try again.")

        while True:
            password = prompt_input("Admin password (min 8 characters)", password=True)
            valid, msg = validate_password(password)
            if not valid:
                print_error(msg)
                continue

            confirm = prompt_input("Confirm password", password=True)
            if password == confirm:
                break
            print_error("Passwords do not match. Please try again.")

        # Offer existing display name as default
        if existing_display_name:
            display_name = prompt_input("Display name (optional)", default=existing_display_name, required=False)
        else:
            display_name = prompt_input("Display name (optional)", required=False)

        # Need to ensure bcrypt is available
        sys.path.insert(0, str(project_root / 'backend'))
        user_id = create_admin_user(project_root, email, password, display_name or None)

        # Prompt for Coinbase credentials if user was created
        if user_id:
            api_key_name, api_private_key = prompt_for_coinbase_credentials()
            if api_key_name and api_private_key:
                create_coinbase_account(project_root, user_id, api_key_name, api_private_key)

    # Seed or repair idempotent admin defaults for both fresh and rerun setup.
    if user_id:
        seed_rbac_defaults(project_root, user_id)
        seed_coin_categorizations(project_root, user_id)
        create_paper_trading_account(project_root, user_id)

    # Step 6: Service Installation
    print_step(6, "Service Installation (Optional)")

    if os_type == 'linux':
        print_info("Linux detected - can create systemd service files")
        app_services_created = False
        service_user = current_user
        if prompt_yes_no("Create systemd service files for auto-start?", default='no'):
            service_user = prompt_input("User to run services as", default=current_user)
            app_services_created = create_systemd_service(project_root, service_user)

        print()
        print_info("Database cleanup prevents log tables from bloating the database.")
        install_db_cleanup = False
        if prompt_yes_no("Create database cleanup timer (runs daily at 3 AM)?", default='yes'):
            service_user = prompt_input("User to run cleanup as", default=current_user)
            install_db_cleanup = create_db_cleanup_systemd(project_root, service_user)

        if app_services_created:
            if prompt_yes_no("Install, enable, and start systemd services now (requires sudo)?", default='no'):
                install_systemd_services(project_root, install_db_cleanup=install_db_cleanup)

    elif os_type == 'mac':
        print_info("macOS detected - can create launchd plist files")
        app_services_created = False
        if prompt_yes_no("Create launchd plist files for auto-start?", default='no'):
            app_services_created = create_launchd_plist(project_root, current_user)

        print()
        print_info("Database cleanup prevents log tables from bloating the database.")
        install_db_cleanup = False
        if prompt_yes_no("Create database cleanup job (runs daily at 3 AM)?", default='yes'):
            install_db_cleanup = create_db_cleanup_launchd(project_root, current_user)

        if app_services_created:
            if prompt_yes_no("Install and load LaunchAgents now?", default='no'):
                install_launchd_services(project_root, install_db_cleanup=install_db_cleanup)

    else:
        print_warning("Unknown OS - skipping service installation")

    # Step 7: Start Services
    print_step(7, "Start Services")

    if prompt_yes_no("Start services now?"):
        start_services_manually(project_root)

        print()
        print_header("Setup Complete!")
        print()
        print(f"{Colors.GREEN}{Colors.BOLD}Zenith Grid is now running!{Colors.ENDC}")
        print()
        print("Access the application at:")
        print(f"  {Colors.CYAN}http://localhost:5173{Colors.ENDC}")
        print()
        print("Backend API is available at:")
        print(f"  {Colors.CYAN}http://localhost:8100{Colors.ENDC}")
        print()
        print("To stop services, press Ctrl+C or kill the processes.")
        print()

        # Keep script running to maintain child processes
        print_info("Press Enter to exit setup (services will continue running in background)...")
        input()
    else:
        print()
        print_header("Setup Complete!")
        print()
        print("To start the application manually:")
        print()
        print("  Backend:")
        print(f"    cd {project_root}/backend")
        print("    ./venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8100")
        print()
        print("  Frontend:")
        print(f"    cd {project_root}/frontend")
        print("    npm run dev -- --host 0.0.0.0")
        print()
        print("Then access the application at:")
        print(f"  {Colors.CYAN}http://localhost:5173{Colors.ENDC}")

    return True


def run_services_only():
    """Create and optionally install service files only (skip full setup)"""
    print_header("Zenith Grid Service Installation")

    project_root = get_project_root()
    os_type = detect_os()
    current_user = os.getenv('USER', 'user')

    print(f"Project directory: {project_root}")
    print(f"Detected OS: {os_type.capitalize()}")
    print(f"Current user: {current_user}")
    print()

    if os_type == 'linux':
        print_info("Linux detected - creating systemd service files")
        service_user = prompt_input("User to run services as", default=current_user)
        if not create_systemd_service(project_root, service_user):
            return False

        # Database cleanup service
        print()
        print_info("Database cleanup prevents log tables from bloating the database.")
        install_db_cleanup = prompt_yes_no("Create database cleanup timer (runs daily at 3 AM)?", default='yes')
        if install_db_cleanup:
            create_db_cleanup_systemd(project_root, service_user)

        print()
        if prompt_yes_no("Install services now (requires sudo)?"):
            services_dir = project_root / 'deployment'
            backend_path = services_dir / 'zenith-backend.service'
            frontend_path = services_dir / 'zenith-frontend.service'

            print_info("Installing systemd services...")
            try:
                subprocess.run(['sudo', 'cp', str(backend_path), '/etc/systemd/system/'], check=True)
                subprocess.run(['sudo', 'cp', str(frontend_path), '/etc/systemd/system/'], check=True)

                # Install db cleanup if created
                if install_db_cleanup:
                    cleanup_service_path = services_dir / 'zenith-db-cleanup.service'
                    cleanup_timer_path = services_dir / 'zenith-db-cleanup.timer'
                    subprocess.run(['sudo', 'cp', str(cleanup_service_path), '/etc/systemd/system/'], check=True)
                    subprocess.run(['sudo', 'cp', str(cleanup_timer_path), '/etc/systemd/system/'], check=True)

                subprocess.run(['sudo', 'systemctl', 'daemon-reload'], check=True)
                print_success("Service files installed")

                if prompt_yes_no("Enable services to start on boot?"):
                    subprocess.run(['sudo', 'systemctl', 'enable', 'zenith-backend', 'zenith-frontend'], check=True)
                    if install_db_cleanup:
                        subprocess.run(['sudo', 'systemctl', 'enable', 'zenith-db-cleanup.timer'], check=True)
                    print_success("Services enabled")

                if prompt_yes_no("Start services now?"):
                    subprocess.run(['sudo', 'systemctl', 'start', 'zenith-backend', 'zenith-frontend'], check=True)
                    if install_db_cleanup:
                        subprocess.run(['sudo', 'systemctl', 'start', 'zenith-db-cleanup.timer'], check=True)
                    print_success("Services started")
                    print()
                    print(f"Access the application at: {Colors.CYAN}http://localhost:5173{Colors.ENDC}")

            except subprocess.CalledProcessError as e:
                print_error(f"Failed to install services: {e}")
                return False

    elif os_type == 'mac':
        print_info("macOS detected - creating launchd plist files")
        if not create_launchd_plist(project_root, current_user):
            return False

        # Database cleanup service
        print()
        print_info("Database cleanup prevents log tables from bloating the database.")
        install_db_cleanup = prompt_yes_no("Create database cleanup job (runs daily at 3 AM)?", default='yes')
        if install_db_cleanup:
            create_db_cleanup_launchd(project_root, current_user)

        print()
        print_info(
            "Redis is required for rate limits, WebSocket fan-out, and trading leadership."
        )
        if prompt_yes_no("Set up Redis via 'brew services' now (auto-starts on login)?", default='yes'):
            if not ensure_redis_available():
                print_warning(
                    "Redis is not available; the backend LaunchAgent will not start "
                    "until Redis is installed and running."
                )

        print()
        if prompt_yes_no("Install LaunchAgents now?"):
            plist_dir = project_root / 'deployment'
            backend_plist = plist_dir / 'com.zenithgrid.backend.plist'
            frontend_plist = plist_dir / 'com.zenithgrid.frontend.plist'
            launch_agents_dir = Path.home() / 'Library' / 'LaunchAgents'

            print_info("Installing LaunchAgents...")
            try:
                # Ensure LaunchAgents directory exists
                launch_agents_dir.mkdir(parents=True, exist_ok=True)

                # Copy plist files
                shutil.copy(backend_plist, launch_agents_dir / 'com.zenithgrid.backend.plist')
                shutil.copy(frontend_plist, launch_agents_dir / 'com.zenithgrid.frontend.plist')
                if install_db_cleanup:
                    cleanup_plist = plist_dir / 'com.zenithgrid.db-cleanup.plist'
                    shutil.copy(cleanup_plist, launch_agents_dir / 'com.zenithgrid.db-cleanup.plist')
                print_success("Plist files copied to ~/Library/LaunchAgents/")

                if prompt_yes_no("Load services now (start on boot)?"):
                    # Unload first if already loaded (ignore errors)
                    backend_plist_path = str(
                        launch_agents_dir / 'com.zenithgrid.backend.plist'
                    )
                    frontend_plist_path = str(
                        launch_agents_dir / 'com.zenithgrid.frontend.plist'
                    )
                    cleanup_plist_path = str(
                        launch_agents_dir / 'com.zenithgrid.db-cleanup.plist'
                    )
                    subprocess.run(
                        ['launchctl', 'unload', backend_plist_path],
                        capture_output=True
                    )
                    subprocess.run(
                        ['launchctl', 'unload', frontend_plist_path],
                        capture_output=True
                    )
                    if install_db_cleanup:
                        subprocess.run(
                            ['launchctl', 'unload', cleanup_plist_path],
                            capture_output=True
                        )

                    # Load services
                    subprocess.run(
                        ['launchctl', 'load', backend_plist_path],
                        check=True
                    )
                    subprocess.run(
                        ['launchctl', 'load', frontend_plist_path],
                        check=True
                    )
                    if install_db_cleanup:
                        subprocess.run(
                            ['launchctl', 'load', cleanup_plist_path],
                            check=True
                        )
                    print_success("Services loaded and will start on boot")
                    print()
                    print_info("Services are starting... wait a few seconds then access:")
                    print(f"  {Colors.CYAN}http://localhost:5173{Colors.ENDC}")
                    print()
                    print("To check service status:")
                    print("  launchctl list | grep zenithgrid")
                    print()
                    print("To view logs:")
                    print("  tail -f /tmp/zenith-backend.log")
                    print("  tail -f /tmp/zenith-frontend.log")
                    if install_db_cleanup:
                        print("  tail -f /tmp/zenith-db-cleanup.log")

            except Exception as e:
                print_error(f"Failed to install services: {e}")
                return False
    else:
        print_error("Unknown OS - cannot create service files")
        return False

    print()
    print_header("Service Installation Complete!")
    return True


def run_uninstall_services():
    """Stop and remove service files"""
    print_header("Zenith Grid Service Removal")

    project_root = get_project_root()
    os_type = detect_os()

    print(f"Project directory: {project_root}")
    print(f"Detected OS: {os_type.capitalize()}")
    print()

    if os_type == 'linux':
        print_info("Removing systemd services...")

        backend_service = Path('/etc/systemd/system/zenith-backend.service')
        frontend_service = Path('/etc/systemd/system/zenith-frontend.service')
        cleanup_service = Path('/etc/systemd/system/zenith-db-cleanup.service')
        cleanup_timer = Path('/etc/systemd/system/zenith-db-cleanup.timer')

        # Check if services exist
        backend_exists = backend_service.exists()
        frontend_exists = frontend_service.exists()
        cleanup_service_exists = cleanup_service.exists()
        cleanup_timer_exists = cleanup_timer.exists()

        if not backend_exists and not frontend_exists and not cleanup_timer_exists:
            print_warning("No Zenith Grid services found installed")
            return True

        try:
            # Stop services first
            print_info("Stopping services...")
            subprocess.run(['sudo', 'systemctl', 'stop', 'zenith-backend'], capture_output=True)
            subprocess.run(['sudo', 'systemctl', 'stop', 'zenith-frontend'], capture_output=True)
            subprocess.run(['sudo', 'systemctl', 'stop', 'zenith-db-cleanup.timer'], capture_output=True)
            print_success("Services stopped")

            # Disable services
            print_info("Disabling services...")
            subprocess.run(['sudo', 'systemctl', 'disable', 'zenith-backend'], capture_output=True)
            subprocess.run(['sudo', 'systemctl', 'disable', 'zenith-frontend'], capture_output=True)
            subprocess.run(['sudo', 'systemctl', 'disable', 'zenith-db-cleanup.timer'], capture_output=True)
            print_success("Services disabled")

            # Remove service files
            print_info("Removing service files...")
            if backend_exists:
                subprocess.run(['sudo', 'rm', str(backend_service)], check=True)
                print_success(f"Removed {backend_service}")
            if frontend_exists:
                subprocess.run(['sudo', 'rm', str(frontend_service)], check=True)
                print_success(f"Removed {frontend_service}")
            if cleanup_service_exists:
                subprocess.run(['sudo', 'rm', str(cleanup_service)], check=True)
                print_success(f"Removed {cleanup_service}")
            if cleanup_timer_exists:
                subprocess.run(['sudo', 'rm', str(cleanup_timer)], check=True)
                print_success(f"Removed {cleanup_timer}")

            # Reload systemd
            subprocess.run(['sudo', 'systemctl', 'daemon-reload'], check=True)
            print_success("Systemd reloaded")

        except subprocess.CalledProcessError as e:
            print_error(f"Failed to remove services: {e}")
            return False

    elif os_type == 'mac':
        print_info("Removing launchd services...")

        launch_agents_dir = Path.home() / 'Library' / 'LaunchAgents'
        backend_plist = launch_agents_dir / 'com.zenithgrid.backend.plist'
        frontend_plist = launch_agents_dir / 'com.zenithgrid.frontend.plist'
        cleanup_plist = launch_agents_dir / 'com.zenithgrid.db-cleanup.plist'

        # Check if services exist
        backend_exists = backend_plist.exists()
        frontend_exists = frontend_plist.exists()
        cleanup_exists = cleanup_plist.exists()

        if not backend_exists and not frontend_exists and not cleanup_exists:
            print_warning("No Zenith Grid services found installed")
            return True

        try:
            # Unload services first (stop them)
            print_info("Unloading services...")
            if backend_exists:
                subprocess.run(['launchctl', 'unload', str(backend_plist)], capture_output=True)
            if frontend_exists:
                subprocess.run(['launchctl', 'unload', str(frontend_plist)], capture_output=True)
            if cleanup_exists:
                subprocess.run(['launchctl', 'unload', str(cleanup_plist)], capture_output=True)
            print_success("Services unloaded (stopped)")

            # Remove plist files
            print_info("Removing plist files...")
            if backend_exists:
                backend_plist.unlink()
                print_success(f"Removed {backend_plist}")
            if frontend_exists:
                frontend_plist.unlink()
                print_success(f"Removed {frontend_plist}")
            if cleanup_exists:
                cleanup_plist.unlink()
                print_success(f"Removed {cleanup_plist}")

        except Exception as e:
            print_error(f"Failed to remove services: {e}")
            return False

    else:
        print_error("Unknown OS - cannot remove services")
        return False

    # Also remove local deployment files if they exist
    deployment_dir = project_root / 'deployment'
    if deployment_dir.exists():
        if prompt_yes_no("Also remove local service files in deployment/?", default='no'):
            try:
                shutil.rmtree(deployment_dir)
                print_success("Removed deployment/ directory")
            except Exception as e:
                print_warning(f"Could not remove deployment/: {e}")

    print()
    print_header("Service Removal Complete!")
    print()
    print("Services have been stopped and removed.")
    print("To run Zenith Grid manually:")
    print()
    print("  Backend:")
    print(f"    cd {project_root}/backend")
    print("    ./venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8100")
    print()
    print("  Frontend:")
    print(f"    cd {project_root}/frontend")
    print("    npm run dev -- --host 0.0.0.0")
    print()
    return True


def run_cleanup():
    """Remove dependencies and optionally database for fresh setup"""
    print_header("Zenith Grid Cleanup")

    project_root = get_project_root()

    print(f"Project directory: {project_root}")
    print()

    venv_path = project_root / 'backend' / 'venv'
    node_modules_path = project_root / 'frontend' / 'node_modules'
    db_path = project_root / 'backend' / 'trading.db'
    env_path = project_root / 'backend' / '.env'
    deployment_path = project_root / 'deployment'

    # Show what exists
    print_info("Current state:")
    print(f"  Python venv:      {'exists' if venv_path.exists() else 'not found'}")
    print(f"  node_modules:     {'exists' if node_modules_path.exists() else 'not found'}")
    print(f"  Database:         {'exists' if db_path.exists() else 'not found'}")
    print(f"  .env file:        {'exists' if env_path.exists() else 'not found'}")
    print(f"  deployment/:      {'exists' if deployment_path.exists() else 'not found'}")
    print()

    # Always remove venv and node_modules
    if venv_path.exists():
        print_info("Removing Python virtual environment...")
        try:
            shutil.rmtree(venv_path)
            print_success(f"Removed {venv_path}")
        except Exception as e:
            print_error(f"Failed to remove venv: {e}")

    if node_modules_path.exists():
        print_info("Removing node_modules...")
        try:
            shutil.rmtree(node_modules_path)
            print_success(f"Removed {node_modules_path}")
        except Exception as e:
            print_error(f"Failed to remove node_modules: {e}")

    # Clean Vite cache (can cause "Outdated Optimize Dep" errors)
    vite_cache = project_root / 'frontend' / 'node_modules' / '.vite'
    if vite_cache.exists():
        print_info("Removing Vite cache...")
        try:
            shutil.rmtree(vite_cache)
            print_success(f"Removed {vite_cache}")
        except Exception as e:
            print_error(f"Failed to remove Vite cache: {e}")

    # Clean Python cache files
    pycache_count = 0
    for pycache in project_root.rglob('__pycache__'):
        try:
            shutil.rmtree(pycache)
            pycache_count += 1
        except Exception:
            pass
    if pycache_count > 0:
        print_success(f"Removed {pycache_count} __pycache__ directories")

    # Ask about database
    if db_path.exists():
        print()
        print_warning("Database contains user accounts, bots, and trading history!")
        if prompt_yes_no("Delete database (trading.db)?", default='no'):
            try:
                db_path.unlink()
                print_success(f"Removed {db_path}")
            except Exception as e:
                print_error(f"Failed to remove database: {e}")

            # Also look for database backups
            backend_path = project_root / 'backend'
            backups = list(backend_path.glob('trading.db*backup*')) + list(backend_path.glob('*.db.bak'))
            if backups:
                print_info(f"Found {len(backups)} database backup(s)")
                if prompt_yes_no("Delete database backups too?", default='no'):
                    for backup in backups:
                        try:
                            backup.unlink()
                            print_success(f"Removed {backup.name}")
                        except Exception as e:
                            print_warning(f"Failed to remove {backup.name}: {e}")

    # Ask about .env
    if env_path.exists():
        print()
        print_warning(".env contains API keys and configuration!")
        if prompt_yes_no("Delete .env file?", default='no'):
            try:
                env_path.unlink()
                print_success(f"Removed {env_path}")
            except Exception as e:
                print_error(f"Failed to remove .env: {e}")

            # Check for .env backups
            env_backups = list((project_root / 'backend').glob('.env.backup*'))
            if env_backups:
                if prompt_yes_no("Delete .env backups too?", default='no'):
                    for backup in env_backups:
                        try:
                            backup.unlink()
                            print_success(f"Removed {backup.name}")
                        except Exception as e:
                            print_warning(f"Failed to remove {backup.name}: {e}")

    # Ask about deployment directory - but warn about git-tracked files
    if deployment_path.exists():
        # Check for generated (non-git-tracked) files like plist files
        generated_files = list(deployment_path.glob('*.plist'))

        if generated_files:
            print()
            print_info(f"Found {len(generated_files)} generated plist file(s) in deployment/")
            if prompt_yes_no("Delete generated service files (keeps git-tracked scripts)?", default='no'):
                for f in generated_files:
                    try:
                        f.unlink()
                        print_success(f"Removed {f.name}")
                    except Exception as e:
                        print_warning(f"Failed to remove {f.name}: {e}")
        else:
            print()
            print_warning("deployment/ contains git-tracked deployment scripts")
            print_info("  These are templates for Linux/EC2 production deployment")
            print_info("  Use 'git checkout deployment/' to restore if deleted")

    print()
    print_header("Cleanup Complete!")
    print()
    print("You can now run a fresh setup with:")
    print(f"  cd {project_root}")
    print("  python3 setup.py")
    print()
    return True


def main():
    """Main entry point with argument parsing"""
    parser = argparse.ArgumentParser(
        description='Zenith Grid Setup Wizard',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python3 setup.py                      Full interactive setup
  python3 setup.py --services-only      Create and install service files only
  python3 setup.py --uninstall-services Stop and remove installed services
  python3 setup.py --cleanup            Remove dependencies for fresh setup
        """
    )
    parser.add_argument(
        '--services-only',
        action='store_true',
        help='Only create/install service files (skip full setup)'
    )
    parser.add_argument(
        '--uninstall-services',
        action='store_true',
        help='Stop and remove installed service files'
    )
    parser.add_argument(
        '--cleanup',
        action='store_true',
        help='Remove venv, node_modules, and optionally db/.env for fresh setup'
    )
    parser.add_argument(
        '--gui',
        action='store_true',
        help='Launch the browser-based setup wizard instead of the CLI'
    )

    args = parser.parse_args()

    if args.cleanup:
        return run_cleanup()
    elif args.uninstall_services:
        return run_uninstall_services()
    elif args.services_only:
        return run_services_only()
    elif args.gui:
        return run_gui()
    else:
        return run_setup()


def run_gui():
    """Launch the local browser-based setup wizard (installer/web_server.py)."""
    from installer.web_server import serve
    serve()
    return True


if __name__ == '__main__':
    try:
        success = main()
        sys.exit(0 if success else 1)
    except KeyboardInterrupt:
        print("\n\nSetup cancelled by user.")
        sys.exit(1)
    except Exception as e:
        print_error(f"Unexpected error: {e}")
        sys.exit(1)
