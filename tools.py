"""Maintenance commands.

    python tools.py restore backups\\20261222_193000_easytrade_db_recalc.sql.gz --database easytrade_db
    python tools.py clone-test-db [--source easytrade_db] [--target easytrade_db_test]
    python tools.py backup [--database easytrade_db]

Restore replaces the tables contained in the dump (operations_additional_prop and
dir_avg_cost for recalculation backups). Close EasyTrade cash registers first.
"""

import argparse
import sys

from app import db, recalc


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("restore", help="load a .sql/.sql.gz backup into a database")
    r.add_argument("file")
    r.add_argument("--database", required=True)
    r.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    c = sub.add_parser("clone-test-db", help="full copy of the database for testing apply")
    c.add_argument("--source", default=db.settings()["database"])
    c.add_argument("--target", default="easytrade_db_test")
    b = sub.add_parser("backup", help="back up operations_additional_prop and dir_avg_cost")
    b.add_argument("--database", default=db.settings()["database"])
    a = ap.parse_args()

    if a.cmd == "restore":
        if not a.yes and input(f"Restore {a.file} into {a.database}? Type YES: ") != "YES":
            sys.exit("cancelled")
        recalc.restore(a.file, a.database)
        print("restored")
    elif a.cmd == "clone-test-db":
        dump = recalc.clone_database(a.source, a.target)
        print(f"{a.source} copied to {a.target} (dump {dump})")
    elif a.cmd == "backup":
        print(recalc.backup(a.database, label="manual"))


if __name__ == "__main__":
    main()
