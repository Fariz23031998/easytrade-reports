"""Read-only access to the EasyTrade MySQL database (credentials come from app/db.py / .env).

    python query.py "SELECT gd_code, gd_name FROM dir_goods LIMIT 5"
    python query.py -f report.sql --format csv --out exports/report.csv --max-rows 0
    python query.py --tables [LIKE_PATTERN]
    python query.py --describe operations
    python query.py --db easytrade_db_test "SELECT COUNT(*) FROM operations"

Only SELECT / SHOW / DESCRIBE / EXPLAIN are accepted; the transaction is always rolled back.
Writes go through tools.py (backup / restore / clone-test-db) or app code, never through this script.
"""

import argparse
import csv
import json
import re
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[4]))
from app import db  # noqa: E402

READ_KEYWORDS = {"SELECT", "SHOW", "DESCRIBE", "DESC", "EXPLAIN"}
FORBIDDEN = re.compile(r"\b(INTO\s+(OUT|DUMP)FILE|FOR\s+UPDATE|LOCK\s+IN\s+SHARE\s+MODE)\b", re.I)


def strip_comments(sql):
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.S)
    return re.sub(r"(--\s|#)[^\n]*", " ", sql).strip()


def check_read_only(sql):
    body = strip_comments(sql).rstrip(";").strip()
    if not body:
        sys.exit("empty query")
    if ";" in body:
        sys.exit("only one statement per call")
    if body.split(None, 1)[0].upper() not in READ_KEYWORDS:
        sys.exit("read-only: only SELECT / SHOW / DESCRIBE / EXPLAIN are allowed")
    if FORBIDDEN.search(body):
        sys.exit("read-only: INTO OUTFILE / FOR UPDATE / LOCK IN SHARE MODE are not allowed")
    return body


def plain(v):
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, (datetime, date, time)):
        return v.isoformat(sep=" ") if isinstance(v, datetime) else v.isoformat()
    if isinstance(v, timedelta):
        s = int(v.total_seconds())
        return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"
    if isinstance(v, bytes):
        return v.decode("utf-8", "replace")
    return v


def print_table(cols, rows, out):
    cells = [[("NULL" if r[c] is None else str(r[c])) for c in cols] for r in rows]
    widths = [min(60, max([len(c)] + [len(row[i]) for row in cells])) for i, c in enumerate(cols)]
    fmt = " | ".join(f"{{:<{w}.{w}}}" for w in widths)
    out.write(fmt.format(*cols) + "\n" + "-+-".join("-" * w for w in widths) + "\n")
    for row in cells:
        out.write(fmt.format(*row) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sql", nargs="?", help="SQL text (or use -f)")
    ap.add_argument("-f", "--file", help="read SQL from a file")
    ap.add_argument("--db", help="database name (default EASYTRADE_DB_NAME)")
    ap.add_argument("--tables", nargs="?", const="%", metavar="LIKE", help="list tables with row estimates")
    ap.add_argument("--describe", metavar="TABLE", help="columns, types and keys of a table")
    ap.add_argument("--format", choices=("table", "csv", "json"), default="table")
    ap.add_argument("--out", help="write the result to a file instead of stdout")
    ap.add_argument("--max-rows", type=int, default=200, help="row cap, 0 = unlimited (default 200)")
    a = ap.parse_args()

    database = db.settings(a.db)["database"]
    params = ()
    if a.tables:
        sql = ("SELECT table_name, table_rows, ROUND((data_length + index_length) / 1048576, 1) mb "
               "FROM information_schema.tables WHERE table_schema = %s AND table_name LIKE %s ORDER BY table_name")
        params = (database, a.tables)
    elif a.describe:
        sql = ("SELECT column_name, column_type, column_key, is_nullable, column_default, column_comment "
               "FROM information_schema.columns WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position")
        params = (database, a.describe)
    else:
        text = Path(a.file).read_text(encoding="utf-8-sig") if a.file else a.sql
        if not text:
            ap.error("give SQL text, -f FILE, --tables or --describe")
        sql = check_read_only(text).replace("%", "%%")

    conn = db.connect(database, autocommit=False)
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d[0] for d in cur.description] if cur.description else []
            rows = cur.fetchall() if a.max_rows == 0 else cur.fetchmany(a.max_rows + 1)
    finally:
        conn.rollback()
        conn.close()

    truncated = a.max_rows and len(rows) > a.max_rows
    rows = [{c: plain(r[c]) for c in cols} for r in rows[:a.max_rows or None]]

    out = open(a.out, "w", encoding="utf-8-sig", newline="") if a.out else sys.stdout
    try:
        if a.format == "csv":
            w = csv.DictWriter(out, cols)
            w.writeheader()
            w.writerows(rows)
        elif a.format == "json":
            json.dump(rows, out, ensure_ascii=False, indent=1, default=str)
            out.write("\n")
        else:
            print_table(cols, rows, out)
    finally:
        if a.out:
            out.close()
    note = f"{len(rows)} row(s) from {db.describe(database)}"
    if truncated:
        note += f" -- truncated at {a.max_rows}, use --max-rows 0 for all"
    print(note, file=sys.stderr)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    main()
