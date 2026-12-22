---
name: easytrade-mysql
description: Query and inspect the EasyTrade point-of-sale MySQL database (easytrade_db) from the easytrade-reports project - sales, purchases, operations, costs, stock, goods, payments. Use when the user asks about EasyTrade data, wants an ad-hoc SQL query, schema lookup, data check, or a new report/query in app/, or mentions easytrade_db, operations, doc_sales, dir_goods or MySQL.
---

# EasyTrade MySQL

The database is the **live production database** of a running shop (EasyTrade cash registers
write to it). The `easytrade` user has ALL privileges, so be careful with anything that writes.

## Connection

- MySQL **5.5.62** at `127.0.0.1:3306`, database `easytrade_db`, test copy `easytrade_db_test`.
- Credentials: `EASYTRADE_DB_*` in the project `.env`, falling back to
  `C:/Program Files (x86)/EasyTrade/.env`. `app/db.py` loads them. Never print or copy the password.
- Python: `C:/Users/Administrator/AppData/Local/Python/bin/python3.exe` (has pymysql).
- Client binaries: `C:/MySQL/bin/mysql.exe`, `mysqldump.exe`.

## Running queries

Run the read-only helper from the project root (`C:/projects/easytrade-reports`):

```powershell
$py = "C:\Users\Administrator\AppData\Local\Python\bin\python3.exe"
$q  = ".cursor\skills\easytrade-mysql\scripts\query.py"
& $py $q --tables "doc_%"                 # tables with row counts and size
& $py $q --describe operations            # columns, types, keys
& $py $q "SELECT gd_code, gd_name FROM dir_goods WHERE gd_code = 10003"
& $py $q -f query.sql --format csv --out exports\result.csv --max-rows 0
& $py $q --db easytrade_db_test "SELECT COUNT(*) n FROM operations"
```

- It accepts only one SELECT / SHOW / DESCRIBE / EXPLAIN statement and always rolls back.
- Output defaults to an aligned table capped at 200 rows. Use `--format csv|json`,
  `--max-rows 0` for no cap, and `--out FILE` (UTF-8 with BOM, so Excel shows Cyrillic correctly).
- Put user exports in `exports/`.

In app code, use `db.connect(database)` from `app/db.py` (DictCursor, utf8, autocommit). Use
`%s` parameters and never format values into SQL strings.

## Writing SQL for MySQL 5.5

- No CTEs (`WITH`), window functions, JSON functions, or `START TRANSACTION READ ONLY`.
  Use derived tables, self-joins, or Python post-processing instead.
- The large tables are `operations`, `operations_additional_prop`, and `operations_analytics`
  (~600k+ rows each). Filter by date, object, or ids, and `EXPLAIN` heavy queries first.
- Filter by date range (`sls_datetime >= 'YYYY-MM-DD' AND sls_datetime < next_day`) rather than `DATE(col) = ...`.
- Skip deleted and unposted rows: `*_performed = 1`, `*_deleted = 0`, `*_deleted_mark = 0`.
- PyMySQL returns `TIME` as `timedelta`. `app/ops.py:to_time` converts it.

For tables, columns, operation types, and join patterns, read [schema.md](schema.md).

## Changing data

The helper does not write. Before any INSERT, UPDATE, DELETE, or DDL:

1. Ask the user for explicit confirmation and show the exact SQL and expected row count
   (a `SELECT COUNT(*)` with the same WHERE clause).
2. Try it on the test database first: `python tools.py clone-test-db`, then run it against
   `easytrade_db_test`.
3. Back up the affected tables, then apply them in one transaction and check the affected
   row counts. Follow the pattern in `app/recalc.py` (`backup`, `apply`):
   `python tools.py backup --database easytrade_db` backs up `operations_additional_prop` and
   `dir_avg_cost`. For other tables, call `recalc.backup(database, tables=(...), label=...)`.
4. Tell the user how to restore: `python tools.py restore backups/<file>.sql.gz --database easytrade_db`.
5. Ask the user to close EasyTrade cash registers before bulk changes or restores.

Keep `oap_last_update` unchanged when updating costs (`SET ..., oap_last_update = oap_last_update`)
so EasyTrade does not resend every row.
