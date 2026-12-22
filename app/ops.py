"""Loading performed operations (+ operations_additional_prop) and reference data."""

import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from datetime import time as dt_time

from . import db

PURCHASE, SALE, WRITEOFF, ENTERED, VENDOR_RETURN, CUSTOMER_RETURN, TRANSFER = 1, 2, 3, 4, 5, 6, 7

TYPE_NAMES = {
    PURCHASE: "Оптовая закупка", SALE: "Продажа", WRITEOFF: "Списание", ENTERED: "Занесение",
    VENDOR_RETURN: "Возврат поставщику", CUSTOMER_RETURN: "Возврат от покупателя", TRANSFER: "Перемещение",
}


@dataclass(slots=True)
class Op:
    id: int
    type: int
    date: date
    qty: float
    positive: bool
    cost: float
    cost_cur: float
    price1: float
    time: dt_time = dt_time(0, 0)
    doc_id: int = 0


def to_time(v):
    """MySQL TIME comes from PyMySQL as timedelta; also accepts time / None."""
    if v is None:
        return dt_time(0, 0)
    if isinstance(v, dt_time):
        return v
    if isinstance(v, timedelta):
        s = int(v.total_seconds()) % 86400
        return dt_time(s // 3600, s % 3600 // 60, s % 60)
    raise TypeError(f"not a time: {v!r}")


@dataclass
class Dataset:
    database: str
    object_id: int
    version: tuple
    loaded_at: datetime
    ops: dict = field(default_factory=dict)      # good_id -> [Op] in posting order (opr_id)
    goods: dict = field(default_factory=dict)    # good_id -> dict(code, name, group)
    stored_avg: dict = field(default_factory=dict)  # good_id -> (avgc_value, avgc_value_cur)


OPS_SQL = """
    SELECT o.opr_id, o.opr_good, o.opr_type, o.opr_date, o.opr_quantity, o.opr_positive,
           p.oap_cost, p.oap_cost_cur, p.oap_price1, o.opr_time, o.opr_document
    FROM operations o
    LEFT JOIN operations_additional_prop p ON p.oap_operation = o.opr_id
    LEFT JOIN doc_purchases d ON d.pur_id = o.opr_document AND o.opr_type = 1
    WHERE o.opr_performed = 1 AND o.opr_object = %s
      AND (o.opr_type <> 1 OR (d.pur_id IS NOT NULL AND d.pur_deleted = 0 AND d.pur_deleted_mark = 0))
    ORDER BY o.opr_id
"""


def data_version(cur):
    """Changes whenever operations or their costs change (used for caching and the apply guard)."""
    cur.execute("SELECT MAX(opr_id) a, MAX(opr_last_update) b, COUNT(*) c FROM operations")
    o = cur.fetchone()
    cur.execute("SELECT MAX(oap_id) a, MAX(oap_last_update) b FROM operations_additional_prop")
    p = cur.fetchone()
    cur.execute("SELECT COUNT(*) c, SUM(pur_deleted) d, SUM(pur_deleted_mark) m FROM doc_purchases")
    d = cur.fetchone()
    return (o["a"], str(o["b"]), o["c"], p["a"], str(p["b"]), d["c"], int(d["d"] or 0), int(d["m"] or 0))


def load_reference(cur, ds):
    cur.execute("SELECT g.gd_id, g.gd_code, g.gd_name, g.gd_group, g.gd_deleted, g.gd_articul, u.unt_name "
                "FROM dir_goods g LEFT JOIN dir_units u ON u.unt_id = g.gd_unit")
    ds.goods = {r["gd_id"]: dict(code=r["gd_code"], name=r["gd_name"], group=r["gd_group"],
                                 deleted=bool(r["gd_deleted"]), articul=r["gd_articul"],
                                 unit=r["unt_name"] or "") for r in cur.fetchall()}
    cur.execute("SELECT avgc_good, avgc_value, avgc_value_cur FROM dir_avg_cost WHERE avgc_object = %s",
                (ds.object_id,))
    ds.stored_avg = {r["avgc_good"]: (float(r["avgc_value"]), float(r["avgc_value_cur"])) for r in cur.fetchall()}


def load(database, object_id):
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            ds = Dataset(database=database, object_id=object_id, version=data_version(cur), loaded_at=datetime.now())
            cur.execute(OPS_SQL, (object_id,))
            ops = defaultdict(list)
            for r in cur.fetchall():
                ops[r["opr_good"]].append(Op(
                    r["opr_id"], r["opr_type"], r["opr_date"], float(r["opr_quantity"]), bool(r["opr_positive"]),
                    float(r["oap_cost"] or 0), float(r["oap_cost_cur"] or 0), float(r["oap_price1"] or 0),
                    to_time(r["opr_time"]), r["opr_document"] or 0))
            ds.ops = dict(ops)
            load_reference(cur, ds)
    finally:
        conn.close()
    return ds


_cache = {}
_lock = threading.Lock()


def get_dataset(database, object_id, force=False):
    """Cached dataset; reloaded when the database data version changes."""
    key = (database, object_id)
    with _lock:
        conn = db.connect(database)
        try:
            with conn.cursor() as cur:
                ver = data_version(cur)
        finally:
            conn.close()
        ds = _cache.get(key)
        if force or ds is None or ds.version != ver:
            ds = load(database, object_id)
            _cache[key] = ds
        return ds


def current_version(database):
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            return data_version(cur)
    finally:
        conn.close()


def objects(database):
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT obj_id, obj_name FROM dir_objects ORDER BY obj_id")
            return cur.fetchall()
    finally:
        conn.close()


def groups(database):
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT grp_id, grp_parent_id, grp_name, grp_depth FROM dir_groups ORDER BY grp_name")
            return cur.fetchall()
    finally:
        conn.close()


def databases():
    conn = db.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW DATABASES LIKE 'easytrade%%'")
            return [list(r.values())[0] for r in cur.fetchall()]
    finally:
        conn.close()


def group_with_children(all_groups, root):
    children = defaultdict(list)
    for g in all_groups:
        children[g["grp_parent_id"]].append(g["grp_id"])
    out, stack = set(), [root]
    while stack:
        g = stack.pop()
        if g not in out:
            out.add(g)
            stack.extend(children[g])
    return out


def parse_codes(text):
    """'10110, 10111 12062' -> {10110, 10111, 12062}"""
    if not text:
        return set()
    return {int(t) for t in text.replace(",", " ").replace(";", " ").split() if t.strip().isdigit()}


def select_goods(ds, codes=None, group_ids=None, include_deleted=True):
    """good_ids of the dataset filtered by good codes and/or a set of group ids."""
    out = []
    for gid in ds.ops.keys() | ds.stored_avg.keys():
        g = ds.goods.get(gid)
        if g is None or (g["deleted"] and not include_deleted):
            continue
        if codes and g["code"] not in codes:
            continue
        if group_ids and g["group"] not in group_ids:
            continue
        out.append(gid)
    return out
