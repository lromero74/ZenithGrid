"""maintenance/cleanup_database.py defaults derive from the checkout, not a user path.

Loaded by path: the script lives outside any package on purpose.
"""
import importlib.util
import os
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
SCRIPT = BACKEND / "maintenance" / "cleanup_database.py"


def _load():
    spec = importlib.util.spec_from_file_location("cleanup_database", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_default_db_path_is_the_backend_database_of_this_checkout():
    mod = _load()
    assert Path(mod.DEFAULT_DB_PATH) == BACKEND / "trading.db"


def test_default_log_path_is_in_the_home_directory():
    mod = _load()
    assert mod.DEFAULT_LOG_PATH == os.path.join(os.path.expanduser("~"), "cleanup-database.log")
