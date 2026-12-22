"""Sales report: by item, by day and by receipt / customer.

Revenue = opr_quantity x oap_price1 of performed sale (2) and customer return (6)
operations; COGS = stored oap_cost, or the recalculated cost (preview) with use_new.
Returns are subtracted (net = sales - returns).
"""

from collections import defaultdict
from datetime import timedelta

from . import costing, db, ops
from .ops import CUSTOMER_RETURN, SALE

VIEWS = {"item": "По товарам", "day": "По дням", "receipt": "По чекам / покупателям"}

ITEM_COLUMNS = [
    ("code", "Код", "t"),
    ("name", "Наименование", "t"),
    ("unit", "Ед. изм.", "t"),
    ("sale_q", "Продано кол-во", "q"),
    ("sale_rev", "Сумма продаж", "m"),
    ("sale_cogs", "Себест. продаж", "m"),
    ("ret_q", "Возвраты кол-во", "q"),
    ("ret_rev", "Сумма возвратов", "m"),
    ("ret_cogs", "Себест. возвратов", "m"),
    ("net_q", "Чистые продажи кол-во", "q"),
    ("net_rev", "Чистая выручка", "m"),
    ("net_cogs", "Чистая себест.", "m"),
    ("gross_profit", "Валовая прибыль", "m"),
    ("margin_pct", "Маржа %", "m"),
]
DAY_COLUMNS = [
    ("date", "Дата", "d"),
    ("receipts", "Чеков", "i"),
    ("sale_rev", "Сумма продаж", "m"),
    ("ret_rev", "Сумма возвратов", "m"),
    ("net_rev", "Чистая выручка", "m"),
    ("net_cogs", "Чистая себест.", "m"),
    ("gross_profit", "Валовая прибыль", "m"),
    ("margin_pct", "Маржа %", "m"),
    ("expenses", "Расходы", "m"),
    ("net_profit", "Чистая прибыль", "m"),
    ("cash_net", "Оплата наличными", "m"),
    ("noncash_net", "Оплата картой/перечисл.", "m"),
]
RECEIPT_COLUMNS = [
    ("sls_id", "№ документа", "i"),
    ("dt", "Дата и время", "t"),
    ("type_name", "Тип", "t"),
    ("customer", "Покупатель", "t"),
    ("status", "Статус", "t"),
    ("qty", "Кол-во", "q"),
    ("amount", "Сумма", "m"),
    ("paid", "Оплачено", "m"),
    ("debt", "Остаток долга", "m"),
    ("cogs", "Себестоимость", "m"),
    ("profit", "Валовая прибыль", "m"),
]
COLUMNS = {"item": ITEM_COLUMNS, "day": DAY_COLUMNS, "receipt": RECEIPT_COLUMNS}
NO_TOTAL = {"margin_pct", "date", "code", "name", "unit", "sls_id", "dt", "type_name", "customer", "status"}
TYPE_NAMES = {SALE: "Продажа", CUSTOMER_RETURN: "Возврат"}
DOC_OK = "s.sls_performed = 1 AND s.sls_deleted = 0 AND s.sls_deleted_mark = 0"


def margin(gp, rev):
    return gp / rev * 100 if abs(rev) > 1e-9 else None


def totals_of(rows, columns):
    t = {k: sum(r[k] or 0 for r in rows) for k, _, kind in columns if kind != "t" and k not in NO_TOTAL}
    if "gross_profit" in t:
        t["margin_pct"] = margin(t["gross_profit"], t["net_rev"])
    return t


def op_costs(ds, gids, use_new):
    """{opr_id: recalculated unit cost} for the goods (empty when stored costs are used)."""
    out = {}
    if use_new:
        for gid in gids:
            rows = ds.ops.get(gid, [])
            res = costing.run(rows, return_at_avg=True)
            for i, o in enumerate(rows):
                out[o.id] = res.cost[i]
    return out


def _period(p):
    return p["start"], p["end"] + timedelta(days=1)


def customer_docs(cur, object_id, customer):
    cur.execute("SELECT sls_id FROM doc_sales WHERE sls_object = %s AND sls_customer = %s", (object_id, customer))
    return {r["sls_id"] for r in cur.fetchall()}


def sale_ops(ds, gids, start, end, docs=None):
    """(gid, op) of sales and customer returns dated within [start, end]."""
    for gid in gids:
        for o in ds.ops.get(gid, []):
            if o.type in (SALE, CUSTOMER_RETURN) and start <= o.date <= end and (docs is None or o.doc_id in docs):
                yield gid, o


def by_item(ds, gids, start, end, docs, costs):
    acc = {}
    for gid, o in sale_ops(ds, gids, start, end, docs):
        r = acc.setdefault(gid, dict.fromkeys(("sale_q", "sale_rev", "sale_cogs", "ret_q", "ret_rev", "ret_cogs"), 0.0))
        cost = costs.get(o.id, o.cost)
        pre = "sale" if o.type == SALE else "ret"
        r[pre + "_q"] += o.qty
        r[pre + "_rev"] += o.qty * o.price1
        r[pre + "_cogs"] += o.qty * cost
    out = []
    for gid, r in acc.items():
        g = ds.goods[gid]
        r.update(code=g["code"], name=g["name"], unit=g.get("unit", ""),
                 net_q=r["sale_q"] - r["ret_q"], net_rev=r["sale_rev"] - r["ret_rev"],
                 net_cogs=r["sale_cogs"] - r["ret_cogs"])
        r["gross_profit"] = r["net_rev"] - r["net_cogs"]
        r["margin_pct"] = margin(r["gross_profit"], r["net_rev"])
        out.append(r)
    out.sort(key=lambda r: (r["name"] or "").lower())
    return out


def by_day(cur, ds, gids, p, docs, costs, filtered):
    days = defaultdict(lambda: dict.fromkeys(("receipts", "sale_rev", "ret_rev", "net_cogs", "expenses",
                                              "cash_net", "noncash_net"), 0.0))
    for _, o in sale_ops(ds, gids, p["start"], p["end"], docs):
        d = days[o.date]
        sign = 1 if o.type == SALE else -1
        d["sale_rev" if o.type == SALE else "ret_rev"] += o.qty * o.price1
        d["net_cogs"] += sign * o.qty * costs.get(o.id, o.cost)
    a, b = _period(p)
    cust = " AND s.sls_customer = %s" if p["customer"] else ""
    extra = (p["customer"],) if p["customer"] else ()
    cur.execute(f"SELECT DATE(s.sls_datetime) d, COUNT(*) n FROM doc_sales s WHERE s.sls_type = 2 AND {DOC_OK} "
                f"AND s.sls_object = %s AND s.sls_datetime >= %s AND s.sls_datetime < %s{cust} GROUP BY 1",
                (p["object_id"], a, b) + extra)
    for r in cur.fetchall():
        days[r["d"]]["receipts"] = r["n"]
    if not filtered:
        cur.execute("SELECT DATE(pmt_datetime0) d, SUM(pmt_value) v FROM doc_payments WHERE pmt_performed = 1 "
                    "AND pmt_operation_type >= 10002 AND pmt_positive = 0 AND pmt_datetime0 >= %s "
                    "AND pmt_datetime0 < %s GROUP BY 1", (a, b))
        for r in cur.fetchall():
            days[r["d"]]["expenses"] = float(r["v"] or 0)
    cur.execute(f"SELECT DATE(pm.pmt_datetime0) d, pm.pmt_type t, "
                f"SUM(IF(pm.pmt_positive = 1, pm.pmt_value, -pm.pmt_value)) v "
                f"FROM doc_payments pm JOIN doc_sales s ON s.sls_id = pm.pmt_document "
                f"WHERE pm.pmt_performed = 1 AND pm.pmt_operation_type IN (2, 6) AND s.sls_object = %s "
                f"AND pm.pmt_datetime0 >= %s AND pm.pmt_datetime0 < %s{cust} GROUP BY 1, 2",
                (p["object_id"], a, b) + extra)
    for r in cur.fetchall():
        if r["t"] == 1:
            days[r["d"]]["cash_net"] += float(r["v"] or 0)
        elif r["t"] in (2, 3, 4):
            days[r["d"]]["noncash_net"] += float(r["v"] or 0)
    out = []
    for d in sorted(days):
        r = days[d]
        r["date"] = d
        r["receipts"] = int(r["receipts"])
        r["net_rev"] = r["sale_rev"] - r["ret_rev"]
        r["gross_profit"] = r["net_rev"] - r["net_cogs"]
        r["margin_pct"] = margin(r["gross_profit"], r["net_rev"])
        r["net_profit"] = r["gross_profit"] - r["expenses"]
        out.append(r)
    return out


def by_receipt(cur, ds, gids, p, costs, item_filter):
    a, b = _period(p)
    where, args = [DOC_OK, "s.sls_object = %s", "s.sls_datetime >= %s", "s.sls_datetime < %s"], [p["object_id"], a, b]
    if p["customer"]:
        where.append("s.sls_customer = %s")
        args.append(p["customer"])
    if p["status"]:
        where.append("s.sls_status = %s")
        args.append(p["status"])
    w = " AND ".join(where)
    cur.execute(f"SELECT s.sls_id, s.sls_type, s.sls_datetime, s.sls_customer, c.cstm_name, st.sords_name "
                f"FROM doc_sales s LEFT JOIN dir_customers c ON c.cstm_id = s.sls_customer "
                f"LEFT JOIN dir_sales_status st ON st.sords_id = s.sls_status WHERE {w} ORDER BY s.sls_datetime, s.sls_id",
                args)
    docs = cur.fetchall()
    cur.execute(f"SELECT pm.pmt_document k, SUM(IF(pm.pmt_positive = 1, pm.pmt_value, -pm.pmt_value)) v "
                f"FROM doc_payments pm JOIN doc_sales s ON s.sls_id = pm.pmt_document "
                f"WHERE pm.pmt_performed = 1 AND pm.pmt_operation_type IN (2, 6) AND {w} GROUP BY 1", args)
    paid = {r["k"]: float(r["v"] or 0) for r in cur.fetchall()}
    ids = {d["sls_id"] for d in docs}
    lines = defaultdict(lambda: [0.0, 0.0, 0.0, 0])  # qty, amount, cogs, line count
    for gid in gids:
        for o in ds.ops.get(gid, []):
            if o.type in (SALE, CUSTOMER_RETURN) and o.doc_id in ids:
                L = lines[o.doc_id]
                L[0] += o.qty
                L[1] += o.qty * o.price1
                L[2] += o.qty * costs.get(o.id, o.cost)
                L[3] += 1
    out = []
    for d in docs:
        L = lines.get(d["sls_id"])
        if item_filter and not L:
            continue
        L = L or [0.0, 0.0, 0.0, 0]
        sign = -1 if d["sls_type"] == CUSTOMER_RETURN else 1
        amount, cogs = sign * L[1], sign * L[2]
        pd = 0.0 if item_filter else paid.get(d["sls_id"], 0.0)
        out.append(dict(sls_id=d["sls_id"], dt=d["sls_datetime"].strftime("%d.%m.%Y %H:%M:%S"),
                        type_name=TYPE_NAMES.get(d["sls_type"], str(d["sls_type"])),
                        customer=d["cstm_name"] or ("—" if not d["sls_customer"] else str(d["sls_customer"])),
                        status=d["sords_name"] or "", qty=sign * L[0], amount=amount, paid=pd,
                        debt=amount - pd, cogs=cogs, profit=amount - cogs))
    return out


def calculate(ds, p, group_ids=None):
    """p: dict(view, start, end, object_id, codes, customer, status, use_new, include_deleted)."""
    gids = ops.select_goods(ds, p["codes"], group_ids, p["include_deleted"])
    item_filter = bool(p["codes"] or group_ids)
    costs = op_costs(ds, gids, p["use_new"])
    conn = db.connect(ds.database)
    try:
        with conn.cursor() as cur:
            docs = customer_docs(cur, p["object_id"], p["customer"]) if p["customer"] else None
            view = p["view"]
            if view == "day":
                rows = by_day(cur, ds, gids, p, docs, costs, item_filter or bool(p["customer"]))
            elif view == "receipt":
                rows = by_receipt(cur, ds, gids, p, costs, item_filter)
            else:
                rows = by_item(ds, gids, p["start"], p["end"], docs, costs)
    finally:
        conn.close()
    return rows, totals_of(rows, COLUMNS[p["view"]])


def customers(database):
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT cstm_id, cstm_name FROM dir_customers WHERE cstm_deleted = 0 ORDER BY cstm_name")
            return cur.fetchall()
    finally:
        conn.close()


def statuses(database):
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT sords_id, sords_name FROM dir_sales_status ORDER BY sords_id")
            return cur.fetchall()
    finally:
        conn.close()
