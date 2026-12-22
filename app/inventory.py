"""Inventory balance (остатки) as of a date and time.

Quantity and moving average cost are computed only from performed operations with
(opr_date, opr_time) <= the cutoff (dir_good_remainders is not used). The retail price
is the one active at the cutoff: current dir_prices value, rolled back through
log_price_changes made after the cutoff. The price type is selectable (default 1, retail).
"""

from datetime import datetime

from . import costing, db, ops

COLUMNS = [
    ("code", "Код", "t"),
    ("name", "Наименование", "t"),
    ("unit", "Ед. изм.", "t"),
    ("qty", "Остаток кол-во", "q"),
    ("avg_cost", "Ср. себестоимость", "m"),
    ("cost_sum", "Сумма себестоимости", "m"),
    ("price", "Розничная цена", "m"),
    ("retail_sum", "Сумма в рознице", "m"),
    ("markup_sum", "Наценка сумма", "m"),
    ("markup_pct", "Наценка %", "m"),
]
TOTAL_KEYS = ("qty", "cost_sum", "retail_sum", "markup_sum")
STOCK_FILTERS = {"nonzero": "ненулевые", "positive": "положительные", "negative": "отрицательные", "all": "все"}
EPS = 1e-9


def historical_prices(current, later_changes):
    """current: {good: price now}; later_changes: [(item, price_old)] for changes after the cutoff,
    oldest first. The first later change of an item holds the price that was active at the cutoff."""
    out = dict(current)
    seen = set()
    for item, price_old in later_changes:
        if item not in seen:
            seen.add(item)
            out[item] = float(price_old or 0)
    return out


RETAIL = 1


def columns(price_name=None, price_type=RETAIL):
    """COLUMNS with the price column titled after the selected price type."""
    if not price_name or price_type == RETAIL:
        return COLUMNS
    titles = {"price": price_name, "retail_sum": f"Сумма по цене «{price_name}»"}
    return [(k, titles.get(k, t), kind) for k, t, kind in COLUMNS]


def price_types(database):
    """[{prct_id, prct_name}] from dir_prices_types."""
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT prct_id, prct_name FROM dir_prices_types ORDER BY prct_id")
            return cur.fetchall()
    finally:
        conn.close()


def load_prices(database, as_of_dt, price_type=RETAIL):
    conn = db.connect(database)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT prc_good, prc_value FROM dir_prices WHERE prc_type = %s AND prc_deleted = 0",
                        (price_type,))
            current = {r["prc_good"]: float(r["prc_value"] or 0) for r in cur.fetchall()}
            cur.execute("SELECT lpc_item, lpc_price_old FROM log_price_changes "
                        "WHERE lpc_pricetype = %s AND lpc_datetime > %s ORDER BY lpc_datetime ASC, lpc_id ASC",
                        (price_type, as_of_dt))
            later = [(r["lpc_item"], r["lpc_price_old"]) for r in cur.fetchall()]
    finally:
        conn.close()
    return historical_prices(current, later)


def good_row(rows, as_of_date, as_of_time, price):
    ops_upto = [o for o in rows if (o.date, o.time) <= (as_of_date, as_of_time)]
    res = costing.run(ops_upto)
    qty = round(res.stock, 6) + 0.0
    avg_cost = res.avg if ops_upto else 0.0
    cost_sum = qty * avg_cost
    retail_sum = qty * price
    return dict(qty=qty, avg_cost=avg_cost, cost_sum=cost_sum, price=price, retail_sum=retail_sum,
                markup_sum=retail_sum - cost_sum,
                markup_pct=(price - avg_cost) / avg_cost * 100 if avg_cost > EPS else None)


def keep(qty, stock_filter):
    if stock_filter == "positive":
        return qty > EPS
    if stock_filter == "negative":
        return qty < -EPS
    if stock_filter == "all":
        return True
    return abs(qty) > EPS


def summarize(rows):
    pos = [r for r in rows if r["qty"] > EPS]
    neg = [r for r in rows if r["qty"] < -EPS]
    totals = {k: sum(r[k] for r in rows) for k in TOTAL_KEYS}
    kpi = dict(count=len(rows), cost_sum=totals["cost_sum"], pos_cost_sum=sum(r["cost_sum"] for r in pos),
               neg_count=len(neg), neg_cost_sum=sum(r["cost_sum"] for r in neg),
               retail_sum=totals["retail_sum"], markup_sum=totals["markup_sum"])
    return totals, kpi


def calculate(ds, prices, as_of_date, as_of_time, codes=None, group_ids=None, stock_filter="nonzero",
              include_deleted=False):
    out = []
    for gid in ops.select_goods(ds, codes, group_ids, include_deleted):
        r = good_row(ds.ops.get(gid, []), as_of_date, as_of_time, prices.get(gid, 0.0))
        if not keep(r["qty"], stock_filter):
            continue
        g = ds.goods[gid]
        r.update(code=g["code"], name=g["name"], unit=g.get("unit", ""))
        out.append(r)
    out.sort(key=lambda r: (r["name"] or "").lower())
    totals, kpi = summarize(out)
    return out, totals, kpi


def as_of(as_of_date, as_of_time):
    return datetime.combine(as_of_date, as_of_time)
