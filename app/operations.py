"""Operations journal: every performed goods operation of the dataset with filters.

Uses the same cached dataset as the other reports (performed operations, purchases of
deleted documents excluded). Counterparty names are loaded only for the shown rows.
"""

from collections import Counter

from . import db, ops
from .ops import CUSTOMER_RETURN, ENTERED, PURCHASE, SALE, TRANSFER, TYPE_NAMES, VENDOR_RETURN, WRITEOFF

COLUMNS = [
    ("id", "№ операции", "i"),
    ("date", "Дата", "d"),
    ("time", "Время", "t"),
    ("type_name", "Тип", "t"),
    ("doc_id", "№ документа", "i"),
    ("counterparty", "Контрагент", "t"),
    ("code", "Код", "t"),
    ("name", "Наименование", "t"),
    ("unit", "Ед. изм.", "t"),
    ("in_q", "Приход кол-во", "q"),
    ("out_q", "Расход кол-во", "q"),
    ("cost", "Себест. ед.", "m"),
    ("cost_sum", "Сумма себест.", "m"),
    ("price", "Цена", "m"),
    ("price_sum", "Сумма по цене", "m"),
]
TOTAL_KEYS = ("in_q", "out_q", "cost_sum", "price_sum")
DIRECTIONS = {"all": "все", "in": "приход", "out": "расход"}
CHUNK = 1000


def counterparty_docs(cur, object_id, customer=None, vendor=None):
    """{(type, doc_id)} of the documents of a customer and/or vendor."""
    out = set()
    if customer:
        cur.execute("SELECT sls_id, sls_type FROM doc_sales WHERE sls_object = %s AND sls_customer = %s",
                    (object_id, customer))
        out |= {(t, r["sls_id"]) for r in cur.fetchall() for t in (SALE, CUSTOMER_RETURN)}
    if vendor:
        cur.execute("SELECT pur_id FROM doc_purchases WHERE pur_object = %s AND pur_vendor = %s", (object_id, vendor))
        out |= {(PURCHASE, r["pur_id"]) for r in cur.fetchall()}
        cur.execute("SELECT rtn_id FROM doc_returns WHERE rtn_object = %s AND rtn_vendor = %s", (object_id, vendor))
        out |= {(VENDOR_RETURN, r["rtn_id"]) for r in cur.fetchall()}
    return out


def select_ops(ds, gids, p, docs=None):
    """[(gid, op)] matching the filters, sorted by date, time and operation id."""
    types = set(p["types"])
    direction, doc = p["direction"], p["doc"]
    out = []
    for gid in gids:
        for o in ds.ops.get(gid, []):
            if not (p["start"] <= o.date <= p["end"]) or o.type not in types:
                continue
            if (direction == "in" and not o.positive) or (direction == "out" and o.positive):
                continue
            if doc and o.doc_id != doc:
                continue
            if docs is not None and (o.type, o.doc_id) not in docs:
                continue
            out.append((gid, o))
    out.sort(key=lambda x: (x[1].date, x[1].time, x[1].id))
    return out


def summarize(matched):
    totals = dict.fromkeys(TOTAL_KEYS, 0.0)
    kpi = dict(count=len(matched), in_cost=0.0, out_cost=0.0, in_price=0.0, out_price=0.0, by_type=Counter())
    for _, o in matched:
        cost_sum = o.qty * o.cost
        kpi["in_price" if o.positive else "out_price"] += o.qty * o.price1
        totals["in_q" if o.positive else "out_q"] += o.qty
        totals["cost_sum"] += cost_sum
        totals["price_sum"] += o.qty * o.price1
        kpi["in_cost" if o.positive else "out_cost"] += cost_sum
        kpi["by_type"][TYPE_NAMES.get(o.type, str(o.type))] += 1
    return totals, kpi


def _fetch(cur, sql, ids):
    ids = sorted(ids)
    for i in range(0, len(ids), CHUNK):
        part = ids[i:i + CHUNK]
        cur.execute(sql.format(",".join(["%s"] * len(part))), part)
        yield from cur.fetchall()


def doc_info(cur, matched):
    """{(type, doc_id): counterparty / note} for the documents of the given operations."""
    by_type = {}
    for _, o in matched:
        if o.doc_id:
            by_type.setdefault(o.type, set()).add(o.doc_id)
    out = {}
    sales_ids = by_type.get(SALE, set()) | by_type.get(CUSTOMER_RETURN, set())
    for r in _fetch(cur, "SELECT s.sls_id k, c.cstm_name v FROM doc_sales s "
                         "LEFT JOIN dir_customers c ON c.cstm_id = s.sls_customer WHERE s.sls_id IN ({})", sales_ids):
        for t in (SALE, CUSTOMER_RETURN):
            out[(t, r["k"])] = r["v"] or ""
    for t, sql in ((PURCHASE, "SELECT d.pur_id k, v.ven_company_name v FROM doc_purchases d "
                              "LEFT JOIN dir_vendors v ON v.ven_id = d.pur_vendor WHERE d.pur_id IN ({})"),
                   (VENDOR_RETURN, "SELECT d.rtn_id k, v.ven_company_name v FROM doc_returns d "
                                   "LEFT JOIN dir_vendors v ON v.ven_id = d.rtn_vendor WHERE d.rtn_id IN ({})")):
        for r in _fetch(cur, sql, by_type.get(t, set())):
            out[(t, r["k"])] = r["v"] or ""
    inout = by_type.get(WRITEOFF, set()) | by_type.get(ENTERED, set())
    for r in _fetch(cur, "SELECT int_id k, int_note v FROM doc_inout WHERE int_id IN ({})", inout):
        for t in (WRITEOFF, ENTERED):
            out[(t, r["k"])] = r["v"] or ""
    for r in _fetch(cur, "SELECT m.mvt_id k, o1.obj_name a, o2.obj_name b FROM doc_movements m "
                         "LEFT JOIN dir_objects o1 ON o1.obj_id = m.mvt_object1 "
                         "LEFT JOIN dir_objects o2 ON o2.obj_id = m.mvt_object2 WHERE m.mvt_id IN ({})",
                    by_type.get(TRANSFER, set())):
        out[(TRANSFER, r["k"])] = f"{r['a'] or '—'} → {r['b'] or '—'}"
    return out


def build_rows(ds, matched, names=None):
    names = names or {}
    out = []
    for gid, o in matched:
        g = ds.goods.get(gid, {})
        out.append(dict(
            id=o.id, date=o.date, time=o.time.strftime("%H:%M:%S"), type_name=TYPE_NAMES.get(o.type, str(o.type)),
            doc_id=o.doc_id, counterparty=names.get((o.type, o.doc_id), ""), code=g.get("code"),
            name=g.get("name"), unit=g.get("unit", ""), in_q=o.qty if o.positive else None,
            out_q=None if o.positive else o.qty, cost=o.cost, cost_sum=o.qty * o.cost, price=o.price1,
            price_sum=o.qty * o.price1))
    return out


def calculate(ds, p, group_ids=None):
    """p: dict(start, end, object_id, codes, types, direction, doc, customer, vendor, include_deleted).
    Returns (matched [(gid, op)], totals, kpi); turn a slice into table rows with rows()."""
    gids = ops.select_goods(ds, p["codes"], group_ids, p["include_deleted"])
    docs = None
    if p["customer"] or p["vendor"]:
        conn = db.connect(ds.database)
        try:
            with conn.cursor() as cur:
                docs = counterparty_docs(cur, p["object_id"], p["customer"], p["vendor"])
        finally:
            conn.close()
    matched = select_ops(ds, gids, p, docs)
    totals, kpi = summarize(matched)
    return matched, totals, kpi


def rows(ds, matched):
    """Table rows (with counterparty names) for the given operations."""
    if not matched:
        return []
    conn = db.connect(ds.database)
    try:
        with conn.cursor() as cur:
            names = doc_info(cur, matched)
    finally:
        conn.close()
    return build_rows(ds, matched, names)


def vendors(database):
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT ven_id, ven_company_name FROM dir_vendors WHERE ven_deleted = 0 "
                        "ORDER BY ven_company_name")
            return cur.fetchall()
    finally:
        conn.close()
