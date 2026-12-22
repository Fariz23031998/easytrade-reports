"""Recalculation of operations_additional_prop.oap_cost / oap_cost_cur: preview, backup, apply."""

import gzip
import os
import pickle
import secrets
import shutil
import subprocess
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

from . import costing, db, excel, ops
from .db import BACKUPS, EXPORTS, LOGS
from .ops import CUSTOMER_RETURN, SALE, TYPE_NAMES

MYSQL_BIN = r"C:\MySQL\bin"
MYSQLDUMP = os.path.join(MYSQL_BIN, "mysqldump.exe")
MYSQL = os.path.join(MYSQL_BIN, "mysql.exe")
COST_TOL = 0.01
REL_TOL = 1e-4  # EasyTrade rounds some averages (19539.685 vs 19539.68509); such noise is not rewritten
DB_TOL = 0.00001  # columns are DOUBLE(19,5)
BATCH = 5000


def differs(new, old):
    return abs(new - old) > max(COST_TOL, abs(old) * REL_TOL)


@dataclass
class Preview:
    id: str
    created: datetime
    database: str
    object_id: int
    mode: str              # "all" | "period"
    start: date | None
    end: date | None
    codes: set
    group_id: int | None
    version: tuple
    update_avg: bool
    changes: list = field(default_factory=list)   # (opr_id, good_id, type, date, qty, old, new, old_cur, new_cur)
    avg_changes: list = field(default_factory=list)  # (good_id, old, new, old_cur, new_cur)
    goods: list = field(default_factory=list)     # per good summary dicts
    totals: dict = field(default_factory=dict)
    missing_avg: int = 0
    applied: str | None = None

    def describe_range(self):
        if self.mode == "all":
            return "вся история"
        return f"{self.start:%d.%m.%Y} – {self.end:%d.%m.%Y}"


def _path(pid, ext):
    if not pid.replace("_", "").isalnum():
        raise ValueError("bad preview id")
    return EXPORTS / f"recalc_{pid}.{ext}"


def build_preview(database, object_id, mode, start, end, codes, group_id):
    ds = ops.get_dataset(database, object_id)
    group_ids = ops.group_with_children(ops.groups(database), group_id) if group_id else None
    update_avg = mode == "all" or (end is not None and end >= date.today())
    p = Preview(
        id=f"{datetime.now():%Y%m%d_%H%M%S}_{secrets.token_hex(3)}", created=datetime.now(),
        database=database, object_id=object_id, mode=mode, start=start, end=end, codes=codes,
        group_id=group_id, version=ds.version, update_avg=update_avg)
    t = defaultdict(float)
    for gid in ops.select_goods(ds, codes, group_ids):
        rows = ds.ops.get(gid, [])
        if not rows:
            continue
        res = costing.run(rows, return_at_avg=True)
        g = ds.goods[gid]
        s = dict(code=g["code"], name=g["name"], changed=0, cogs_old=0.0, cogs_new=0.0, out_diff=0.0,
                 ret_diff=0.0, avg_old=None, avg_new=round(res.avg, 5), stock=round(res.stock, 6) + 0.0)
        for i, o in enumerate(rows):
            if o.positive and o.type != CUSTOMER_RETURN:
                continue
            if mode == "period" and not (start <= o.date <= end):
                continue
            new, new_cur = round(res.cost[i], 5), round(res.cost_cur[i], 5)
            changed = differs(new, o.cost) or differs(new_cur, o.cost_cur)
            if changed:
                p.changes.append((o.id, gid, o.type, o.date, o.qty, o.cost, new, o.cost_cur, new_cur))
                s["changed"] += 1
                s["ret_diff" if o.positive else "out_diff"] += o.qty * (new - o.cost)
            if o.type == SALE:
                s["cogs_old"] += o.qty * o.cost
                s["cogs_new"] += o.qty * (new if changed else o.cost)
        st = ds.stored_avg.get(gid)
        if st:
            s["avg_old"] = st[0]
            if update_avg and (differs(res.avg, st[0]) or differs(res.avg_cur, st[1])):
                p.avg_changes.append((gid, st[0], round(res.avg, 5), st[1], round(res.avg_cur, 5)))
        else:
            p.missing_avg += 1
        s["cogs_diff"] = s["cogs_new"] - s["cogs_old"]
        t["cogs_old"] += s["cogs_old"]
        t["cogs_new"] += s["cogs_new"]
        t["out_diff"] += s["out_diff"]
        t["ret_diff"] += s["ret_diff"]
        if s["changed"] or (update_avg and s["avg_old"] is not None and differs(s["avg_new"], s["avg_old"])):
            p.goods.append(s)
    p.goods.sort(key=lambda s: -(abs(s["out_diff"]) + abs(s["ret_diff"])))
    t["cogs_diff"] = t["cogs_new"] - t["cogs_old"]
    t["operations"] = len(p.changes)
    t["sales"] = sum(1 for c in p.changes if c[2] == SALE)
    t["returns"] = sum(1 for c in p.changes if c[2] == CUSTOMER_RETURN)
    t["goods"] = len(p.goods)
    t["avg_changes"] = len(p.avg_changes)
    p.totals = dict(t)
    with open(_path(p.id, "pkl"), "wb") as f:
        pickle.dump(p, f)
    write_diff_xlsx(p, ds)
    return p


def load_preview(pid):
    with open(_path(pid, "pkl"), "rb") as f:
        return pickle.load(f)


def xlsx_path(pid):
    return _path(pid, "xlsx")


GOOD_COLS = [("code", "Код", "t"), ("name", "Наименование", "t"), ("changed", "Изменено операций", "i"),
             ("cogs_old", "Себест. продаж (было)", "m"), ("cogs_new", "Себест. продаж (стало)", "m"),
             ("cogs_diff", "Разница себест. продаж", "m"), ("out_diff", "Разница всех расходов", "m"),
             ("ret_diff", "Разница возвратов от покупателей", "m"),
             ("avg_old", "dir_avg_cost (было)", "m"), ("avg_new", "Средняя себест. (расчёт)", "m"),
             ("stock", "Остаток", "q")]
OP_COLS = [("opr_id", "Операция", "i"), ("code", "Код", "t"), ("name", "Наименование", "t"),
           ("type", "Тип", "t"), ("date", "Дата", "d"), ("qty", "Кол-во", "q"),
           ("old", "oap_cost (было)", "m"), ("new", "oap_cost (стало)", "m"), ("diff", "Разница x кол-во", "m"),
           ("old_cur", "oap_cost_cur (было)", "m"), ("new_cur", "oap_cost_cur (стало)", "m")]
AVG_COLS = [("code", "Код", "t"), ("name", "Наименование", "t"), ("old", "avgc_value (было)", "m"),
            ("new", "avgc_value (стало)", "m"), ("old_cur", "avgc_value_cur (было)", "m"),
            ("new_cur", "avgc_value_cur (стало)", "m")]


def write_diff_xlsx(p, ds):
    wb = excel.new_workbook()
    ws = wb.active
    ws.title = "Сводка"
    excel.add_info(ws, [
        ("Предпросмотр", p.id), ("База", p.database), ("Объект", p.object_id), ("Диапазон", p.describe_range()),
        ("Коды товаров", ", ".join(map(str, sorted(p.codes))) or "все"), ("Группа", p.group_id or "все"),
        ("Изменено операций", p.totals["operations"]), ("из них продаж", p.totals["sales"]),
        ("из них возвратов от покупателей", p.totals.get("returns", 0)),
        ("Разница возвратов от покупателей", p.totals.get("ret_diff", 0.0)),
        ("Себест. продаж было", p.totals["cogs_old"]), ("Себест. продаж стало", p.totals["cogs_new"]),
        ("Разница себест. продаж", p.totals["cogs_diff"]), ("Обновлять dir_avg_cost", "да" if p.update_avg else "нет"),
        ("Изменений dir_avg_cost", p.totals["avg_changes"]), ("Создано", p.created)])
    excel.add_table(wb.create_sheet("Товары"), GOOD_COLS, p.goods)
    rows = []
    for (oid, gid, typ, d, q, old, new, old_cur, new_cur) in p.changes:
        g = ds.goods.get(gid, {})
        rows.append(dict(opr_id=oid, code=g.get("code"), name=g.get("name"), type=TYPE_NAMES.get(typ, typ),
                         date=d, qty=q, old=old, new=new, diff=q * (new - old), old_cur=old_cur, new_cur=new_cur))
    excel.add_table(wb.create_sheet("Операции"), OP_COLS, rows)
    rows = []
    for (gid, old, new, old_cur, new_cur) in p.avg_changes:
        g = ds.goods.get(gid, {})
        rows.append(dict(code=g.get("code"), name=g.get("name"), old=old, new=new, old_cur=old_cur, new_cur=new_cur))
    excel.add_table(wb.create_sheet("dir_avg_cost"), AVG_COLS, rows)
    wb.save(xlsx_path(p.id))


# ------------------------------------------------------------------ backup / restore
def _defaults_file(database=None):
    s = db.settings(database)
    password = s["password"].replace("\\", "\\\\").replace('"', '\\"')
    fd, path = tempfile.mkstemp(suffix=".cnf", prefix="et_")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(f"[client]\nhost={s['host']}\nport={s['port']}\nuser={s['user']}\npassword=\"{password}\"\n")
    return path


def backup(database, tables=("operations_additional_prop", "dir_avg_cost"), label="recalc"):
    out = BACKUPS / f"{datetime.now():%Y%m%d_%H%M%S}_{database}_{label}.sql.gz"
    cnf = _defaults_file(database)
    err_file = tempfile.TemporaryFile()
    try:
        tail = b""
        with gzip.open(out, "wb") as gz:
            proc = subprocess.Popen(
                [MYSQLDUMP, f"--defaults-extra-file={cnf}", "--single-transaction", "--default-character-set=utf8",
                 database, *tables],
                stdout=subprocess.PIPE, stderr=err_file)
            while chunk := proc.stdout.read(1 << 20):
                gz.write(chunk)
                tail = (tail + chunk)[-300:]
            rc = proc.wait()
        if rc != 0:
            err_file.seek(0)
            raise RuntimeError(f"mysqldump failed: {err_file.read().decode('utf-8', 'replace').strip()}")
        if b"Dump completed" not in tail:
            raise RuntimeError(f"backup {out} is incomplete")
    except Exception:
        out.unlink(missing_ok=True)
        raise
    finally:
        err_file.close()
        os.unlink(cnf)
    return out


def restore(backup_file, database):
    """Loads a .sql or .sql.gz dump into database (tables in the dump are dropped and recreated)."""
    cnf = _defaults_file(database)
    try:
        proc = subprocess.Popen([MYSQL, f"--defaults-extra-file={cnf}", "--default-character-set=utf8", database],
                                stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        opener = gzip.open if str(backup_file).endswith(".gz") else open
        with opener(backup_file, "rb") as f:
            shutil.copyfileobj(f, proc.stdin, 1 << 20)
        proc.stdin.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        if proc.wait() != 0:
            raise RuntimeError(f"mysql restore failed: {err.strip()}")
    finally:
        os.unlink(cnf)


def clone_database(source, target):
    """Full copy of source into target (target is dropped first). Used for testing apply."""
    if target == source or not target.startswith("easytrade_db_"):
        raise ValueError("target must be a separate easytrade_db_* database")
    conn = db.connect(source)
    try:
        with conn.cursor() as cur:
            cur.execute(f"DROP DATABASE IF EXISTS `{target}`")
            cur.execute(f"CREATE DATABASE `{target}` DEFAULT CHARACTER SET utf8")
    finally:
        conn.close()
    dump = backup(source, tables=(), label="full")
    restore(dump, target)
    return dump


def restore_command(backup_file, database):
    return (f'python tools.py restore "{backup_file}" --database {database}')


# ------------------------------------------------------------------------- apply
def apply(pid, confirm):
    p = load_preview(pid)
    if confirm != "APPLY":
        raise ValueError('Введите APPLY для подтверждения.')
    if p.applied:
        raise ValueError(f"Этот предпросмотр уже применён ({p.applied}).")
    if not p.changes and not p.avg_changes:
        raise ValueError("Нет изменений для записи.")
    if ops.current_version(p.database) != p.version:
        raise ValueError("Данные в базе изменились после предпросмотра. Постройте предпросмотр заново.")

    log = [f"{datetime.now():%Y-%m-%d %H:%M:%S} apply preview {p.id}", f"database {db.describe(p.database)}",
           f"object {p.object_id}, range {p.describe_range()}, codes {sorted(p.codes) or 'all'}, group {p.group_id}"]
    t0 = time.time()
    bfile = backup(p.database)
    log.append(f"backup {bfile} ({bfile.stat().st_size:,} bytes, {time.time() - t0:.1f}s)")

    conn = db.connect(p.database, autocommit=False)
    try:
        with conn.cursor() as cur:
            cur.execute("CREATE TEMPORARY TABLE et_recalc_ops (op INT PRIMARY KEY, c DOUBLE(19,5), cc DOUBLE(19,5),"
                        " oc DOUBLE(19,5), occ DOUBLE(19,5)) ENGINE=InnoDB")
            cur.execute("CREATE TEMPORARY TABLE et_recalc_avg (g INT PRIMARY KEY, v DOUBLE(19,5), vc DOUBLE(19,5),"
                        " ov DOUBLE(19,5), ovc DOUBLE(19,5)) ENGINE=InnoDB")
            rows = [(c[0], c[6], c[8], c[5], c[7]) for c in p.changes]
            for i in range(0, len(rows), BATCH):
                cur.executemany("INSERT INTO et_recalc_ops VALUES (%s,%s,%s,%s,%s)", rows[i:i + BATCH])
            arows = [(a[0], a[2], a[4], a[1], a[3]) for a in p.avg_changes]
            for i in range(0, len(arows), BATCH):
                cur.executemany("INSERT INTO et_recalc_avg VALUES (%s,%s,%s,%s,%s)", arows[i:i + BATCH])

            # oap_last_update is kept so EasyTrade does not resend every re-costed operation;
            # dir_avg_cost.avgc_last_update changes so clients pick up the new average.
            n_ops = cur.execute(
                "UPDATE operations_additional_prop p JOIN et_recalc_ops t ON p.oap_operation = t.op "
                "SET p.oap_cost = t.c, p.oap_cost_cur = t.cc, p.oap_last_update = p.oap_last_update "
                "WHERE ABS(p.oap_cost - t.oc) <= %s AND ABS(p.oap_cost_cur - t.occ) <= %s", (DB_TOL, DB_TOL))
            if n_ops != len(rows):
                raise RuntimeError(f"updated {n_ops} operations, expected {len(rows)}: costs changed since the "
                                   "preview, nothing was written")
            n_avg = cur.execute(
                "UPDATE dir_avg_cost a JOIN et_recalc_avg t ON a.avgc_good = t.g AND a.avgc_object = %s "
                "SET a.avgc_value = t.v, a.avgc_value_cur = t.vc "
                "WHERE ABS(a.avgc_value - t.ov) <= %s AND ABS(a.avgc_value_cur - t.ovc) <= %s",
                (p.object_id, DB_TOL, DB_TOL))
            if n_avg != len(arows):
                raise RuntimeError(f"updated {n_avg} dir_avg_cost rows, expected {len(arows)}: values changed "
                                   "since the preview, nothing was written")
        conn.commit()
    except Exception as e:
        conn.rollback()
        log.append(f"ROLLBACK: {e}")
        _write_log(p, log)
        raise
    finally:
        conn.close()

    p.applied = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(_path(p.id, "pkl"), "wb") as f:
        pickle.dump(p, f)
    log += [f"updated operations_additional_prop rows: {n_ops}", f"updated dir_avg_cost rows: {n_avg}",
            f"COGS (sales in range) old {p.totals['cogs_old']:,.2f} new {p.totals['cogs_new']:,.2f} "
            f"diff {p.totals['cogs_diff']:,.2f}",
            f"committed in {time.time() - t0:.1f}s", f"restore: {restore_command(bfile, p.database)}"]
    logfile = _write_log(p, log)
    return dict(ops=n_ops, avg=n_avg, backup=str(bfile), log=str(logfile),
                restore=restore_command(bfile, p.database), seconds=time.time() - t0)


def _write_log(p, lines):
    path = LOGS / f"recalc_{p.id}.log"
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n\n")
    return path
