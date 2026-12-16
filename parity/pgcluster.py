"""Throwaway PostgreSQL 16 cluster for the differential parity suite.

The cluster lives outside the repo (``~/.zenith-parity-pg`` by default,
``PARITY_PG_DIR`` to override), listens on a unix socket in /tmp at
``PARITY_PG_PORT`` (55432), and trusts local connections. The template
database is built from ``parity/schema.sql`` — a schema-only dump of the live
production database — so both backends run against the exact prod schema.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# Under pytest-xdist each worker gets its own cluster, port, and database
# names (suffix _gw<N>); serial runs keep the historical defaults, so the
# ship-rust serial invocation is unchanged.
_WORKER = os.environ.get("PYTEST_XDIST_WORKER", "")
_SUFFIX = f"_{_WORKER}" if _WORKER else ""
_WORKER_INDEX = int(_WORKER[2:]) if _WORKER.startswith("gw") and _WORKER[2:].isdigit() else 0

PORT = int(os.environ.get("PARITY_PG_PORT", "55432")) + (1 + _WORKER_INDEX if _WORKER else 0)
DATA_DIR = Path(os.environ.get("PARITY_PG_DIR", Path.home() / ".zenith-parity-pg"))
if _SUFFIX and "PARITY_PG_DIR" not in os.environ:
    DATA_DIR = DATA_DIR.with_name(DATA_DIR.name + _SUFFIX)
SOCKET_DIR = "/tmp"
SUPERUSER = "postgres"
TEMPLATE_DB = "zenith_parity_tpl" + _SUFFIX
SEED_DB = "zenith_parity_seed" + _SUFFIX
RUN_DB = "zenith_parity_run" + _SUFFIX
SCHEMA_SQL = Path(__file__).with_name("schema.sql")


def _pg_bin(name: str) -> str:
    for candidate in (
        os.environ.get("PARITY_PG_BIN", ""),
        "/opt/homebrew/opt/postgresql@16/bin",
        "/usr/pgsql-16/bin",
        "/usr/lib/postgresql/16/bin",
    ):
        if candidate and Path(candidate, name).exists():
            return str(Path(candidate, name))
    found = shutil.which(name)
    if not found:
        raise RuntimeError(f"PostgreSQL 16 binary {name!r} not found (set PARITY_PG_BIN)")
    return found


def psql(sql: str, db: str = "postgres") -> str:
    out = subprocess.run(
        [_pg_bin("psql"), "-h", SOCKET_DIR, "-p", str(PORT), "-U", SUPERUSER, "-d", db,
         "-v", "ON_ERROR_STOP=1", "-Atq", "-c", sql],
        check=True, capture_output=True, text=True,
    )
    return out.stdout.strip()


def ensure_cluster() -> None:
    """Initialize (once) and start the cluster if it is not running."""
    if not (DATA_DIR / "PG_VERSION").exists():
        subprocess.run(
            [_pg_bin("initdb"), "-D", str(DATA_DIR), "-U", SUPERUSER, "--auth=trust", "-E", "UTF8"],
            check=True, capture_output=True,
        )
    status = subprocess.run([_pg_bin("pg_ctl"), "-D", str(DATA_DIR), "status"], capture_output=True)
    if status.returncode != 0:
        subprocess.run(
            [_pg_bin("pg_ctl"), "-D", str(DATA_DIR), "-l", str(DATA_DIR / "log"), "-w",
             "-o", f"-p {PORT} -k {SOCKET_DIR} -c fsync=off -c max_connections=200", "start"],
            check=True, capture_output=True,
        )


def build_template() -> None:
    """(Re)create the template database from the prod schema dump."""
    psql(f"DROP DATABASE IF EXISTS {TEMPLATE_DB} WITH (FORCE)")
    psql(f"CREATE DATABASE {TEMPLATE_DB}")
    subprocess.run(
        [_pg_bin("psql"), "-h", SOCKET_DIR, "-p", str(PORT), "-U", SUPERUSER, "-d", TEMPLATE_DB,
         "-v", "ON_ERROR_STOP=1", "-q", "-f", str(SCHEMA_SQL)],
        check=True, capture_output=True, text=True,
    )


def clone(db: str, template: str = TEMPLATE_DB) -> None:
    """Fresh copy of ``template`` named ``db`` (drops any existing one)."""
    psql(f"DROP DATABASE IF EXISTS {db} WITH (FORCE)")
    psql(f"CREATE DATABASE {db} TEMPLATE {template}")


def url(db: str, driver: str = "postgresql") -> str:
    return f"{driver}://{SUPERUSER}@127.0.0.1:{PORT}/{db}"
