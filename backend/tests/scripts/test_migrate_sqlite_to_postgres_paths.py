"""scripts/migrate_sqlite_to_postgres.py compiles and carries no personal paths."""
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "migrate_sqlite_to_postgres.py"


def test_script_compiles():
    compile(SCRIPT.read_text(), str(SCRIPT), "exec")


def test_script_text_has_no_personal_host_paths():
    text = SCRIPT.read_text()
    assert "/home/louis" not in text
    assert "/Users/louis" not in text
