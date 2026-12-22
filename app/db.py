"""Connection settings (.env) and pymysql connections."""

import os
from pathlib import Path

import pymysql
import pymysql.cursors

BASE_DIR = Path(__file__).resolve().parent.parent
EXPORTS = BASE_DIR / "exports"
BACKUPS = BASE_DIR / "backups"
LOGS = BASE_DIR / "logs"
for _d in (EXPORTS, BACKUPS, LOGS):
    _d.mkdir(exist_ok=True)

# The project's own .env wins; the EasyTrade folder .env is the fallback so the
# credentials do not have to be duplicated.
ENV_FILES = [BASE_DIR / ".env", Path(r"C:\Program Files (x86)\EasyTrade\.env")]


def load_env(path):
    """KEY=VALUE lines, '#' comments, optional quotes. Real environment variables win."""
    if not os.path.isfile(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            os.environ.setdefault(key, value)


for _f in ENV_FILES:
    load_env(_f)


def settings(database=None):
    return dict(
        host=os.environ.get("EASYTRADE_DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("EASYTRADE_DB_PORT", "3306")),
        user=os.environ.get("EASYTRADE_DB_USER", "easytrade"),
        password=os.environ.get("EASYTRADE_DB_PASSWORD", ""),
        database=database or os.environ.get("EASYTRADE_DB_NAME", "easytrade_db"),
    )


def connect(database=None, autocommit=True):
    s = settings(database)
    return pymysql.connect(
        host=s["host"], port=s["port"], user=s["user"], password=s["password"], database=s["database"],
        charset="utf8", cursorclass=pymysql.cursors.DictCursor, connect_timeout=15,
        read_timeout=600, write_timeout=600, autocommit=autocommit,
    )


def describe(database=None):
    s = settings(database)
    return f"{s['user']}@{s['host']}:{s['port']}/{s['database']}"
