"""ОСВ (оборотно-сальдовая ведомость) per good for a period.

Quantities and flows are taken by opr_date. Opening / closing values are
quantity x moving average (cost engine) at the period start / end. Flow costs are the
stored oap_cost by default, or the recalculated ones (preview, not saved).
"""

from . import costing, ops
from .ops import CUSTOMER_RETURN, ENTERED, PURCHASE, SALE, VENDOR_RETURN, WRITEOFF

# (key, title, kind) kind: q = quantity, m = money, t = text
COLUMNS = [
    ("code", "Код", "t"),
    ("name", "Наименование", "t"),
    ("open_q", "Нач. кол-во", "q"),
    ("open_avg", "Ср. себест. на начало", "m"),
    ("open_v", "Сумма на начало", "m"),
    ("pur_q", "Закуплено кол-во", "q"),
    ("pur_v", "Сумма закупок", "m"),
    ("ent_q", "Занесено кол-во", "q"),
    ("ent_v", "Сумма занесенных", "m"),
    ("ret_q", "Возвр. от покуп. кол-во", "q"),
    ("ret_v", "Себест. возвратов", "m"),
    ("ret_amount", "Сумма возвратов", "m"),
    ("sale_q", "Продано кол-во", "q"),
    ("revenue", "Сумма продаж", "m"),
    ("cogs", "Себест. продаж", "m"),
    ("wo_q", "Списано кол-во", "q"),
    ("wo_v", "Себест. списанных", "m"),
    ("vr_q", "Возвр. поставщ. кол-во", "q"),
    ("vr_v", "Себест. возвр. поставщ.", "m"),
    ("other_q", "Прочее кол-во (+/-)", "q"),
    ("close_q", "Кон. кол-во", "q"),
    ("close_avg", "Ср. себест. на конец", "m"),
    ("close_v", "Сумма на конец", "m"),
    ("profit", "Валовая прибыль", "m"),
    ("check", "Проверка (нач+приход-расход-кон)", "m"),
]
NUMERIC = [k for k, _, kind in COLUMNS if kind != "t"]
NO_TOTAL = {"open_avg", "close_avg"}

FLOW = {
    PURCHASE: ("pur_q", "pur_v"), ENTERED: ("ent_q", "ent_v"), CUSTOMER_RETURN: ("ret_q", "ret_v"),
    SALE: ("sale_q", "cogs"), WRITEOFF: ("wo_q", "wo_v"), VENDOR_RETURN: ("vr_q", "vr_v"),
}


def good_row(rows, res, start, end, use_new):
    """Row for one good. rows: ops in posting order, res: costing.Result."""
    r = dict.fromkeys(NUMERIC, 0.0)
    avg_start = avg_end = None
    other_v = 0.0
    for i, o in enumerate(rows):
        if avg_start is None and o.date >= start:
            avg_start = res.avg_after[i - 1] if i else 0.0
        if avg_end is None and o.date > end:
            avg_end = res.avg_after[i - 1] if i else 0.0
        if o.date < start:
            r["open_q"] += o.qty if o.positive else -o.qty
            continue
        if o.date > end:
            continue
        cost = res.cost[i] if use_new else o.cost
        sign = 1 if o.positive else -1
        f = FLOW.get(o.type)
        if f:
            r[f[0]] += o.qty
            r[f[1]] += o.qty * cost
        else:
            r["other_q"] += sign * o.qty
            other_v += sign * o.qty * cost
        if o.type == SALE:
            r["revenue"] += o.qty * o.price1
        elif o.type == CUSTOMER_RETURN:
            r["ret_amount"] += o.qty * o.price1
    final = res.avg if rows else 0.0
    r["open_avg"] = final if avg_start is None else avg_start
    r["close_avg"] = final if avg_end is None else avg_end
    r["close_q"] = (r["open_q"] + r["pur_q"] + r["ent_q"] + r["ret_q"] + r["other_q"]
                    - r["sale_q"] - r["wo_q"] - r["vr_q"])
    r["open_v"] = r["open_q"] * r["open_avg"]
    r["close_v"] = r["close_q"] * r["close_avg"]
    r["profit"] = (r["revenue"] - r["ret_amount"]) - (r["cogs"] - r["ret_v"])
    r["check"] = (r["open_v"] + r["pur_v"] + r["ent_v"] + r["ret_v"] + other_v
                  - r["cogs"] - r["wo_v"] - r["vr_v"] - r["close_v"])
    return r


def calculate(ds, start, end, codes=None, group_ids=None, use_new=False, include_deleted=False):
    out = []
    for gid in ops.select_goods(ds, codes, group_ids, include_deleted):
        rows = ds.ops.get(gid, [])
        res = costing.run(rows, return_at_avg=use_new)
        r = good_row(rows, res, start, end, use_new)
        for k in ("open_q", "close_q", "other_q"):
            r[k] = round(r[k], 6) + 0.0
        if not any(abs(r[k]) > 1e-6 for k in NUMERIC if k not in NO_TOTAL):
            continue
        g = ds.goods[gid]
        r["code"], r["name"] = g["code"], g["name"]
        out.append(r)
    out.sort(key=lambda r: (r["name"] or "").lower())
    totals = {k: sum(r[k] for r in out) for k in NUMERIC if k not in NO_TOTAL}
    return out, totals
