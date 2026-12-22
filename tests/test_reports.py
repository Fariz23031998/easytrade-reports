import re
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from app import financial, inventory, operations, ops, osv, sales
from app.ops import CUSTOMER_RETURN, Op, PURCHASE, SALE, WRITEOFF

_id = 0


def op(type_, qty, d, t=time(0, 0), cost=0.0, price=0.0, doc=0):
    global _id
    _id += 1
    positive = type_ in (PURCHASE, CUSTOMER_RETURN)
    return Op(_id, type_, d, qty, positive, cost, cost, price, t, doc)


D1, D2 = date(2026, 12, 10), date(2026, 12, 11)


# ------------------------------------------------------------------ unit tests
def test_to_time():
    assert ops.to_time(timedelta(hours=13, minutes=5, seconds=7)) == time(13, 5, 7)
    assert ops.to_time(time(1, 2, 3)) == time(1, 2, 3)
    assert ops.to_time(None) == time(0, 0)


def test_op_positional_backward_compatible():
    o = Op(1, PURCHASE, D1, 2.0, True, 10.0, 10.0, 0.0)
    assert o.time == time(0, 0) and o.doc_id == 0


def test_inventory_sub_day_cutoff():
    rows = [op(PURCHASE, 10, D1, time(9, 0), cost=100),
            op(SALE, 4, D1, time(12, 30, 15)),
            op(PURCHASE, 6, D1, time(15, 0), cost=200),
            op(SALE, 20, D2, time(8, 0))]
    r = inventory.good_row(rows, D1, time(12, 30, 14), price=150)
    assert r["qty"] == 10 and r["avg_cost"] == pytest.approx(100)
    r = inventory.good_row(rows, D1, time(12, 30, 15), price=150)
    assert r["qty"] == 6
    r = inventory.good_row(rows, D1, time(23, 59, 59), price=150)
    assert r["qty"] == 12 and r["avg_cost"] == pytest.approx(150)
    assert r["cost_sum"] == pytest.approx(1800) and r["retail_sum"] == pytest.approx(1800)
    assert r["markup_pct"] == pytest.approx(0)
    r = inventory.good_row(rows, D2, time(23, 59, 59), price=150)
    assert r["qty"] == -8
    r = inventory.good_row(rows, date(2026, 12, 9), time(23, 59, 59), price=150)
    assert r["qty"] == 0 and r["avg_cost"] == 0 and r["markup_pct"] is None


def test_inventory_columns_follow_price_type():
    assert inventory.columns("Розничная цена", 1) is inventory.COLUMNS
    cols = {k: t for k, t, _ in inventory.columns("Оптовая цена", 2)}
    assert cols["price"] == "Оптовая цена" and "Оптовая цена" in cols["retail_sum"]
    assert [k for k, _, _ in inventory.columns("Оптовая цена", 2)] == [k for k, _, _ in inventory.COLUMNS]


def test_inventory_markup_and_filters():
    rows = [op(PURCHASE, 2, D1, cost=100)]
    r = inventory.good_row(rows, D1, time(23, 59, 59), price=130)
    assert r["markup_sum"] == pytest.approx(60) and r["markup_pct"] == pytest.approx(30)
    assert inventory.keep(0.0, "nonzero") is False and inventory.keep(0.0, "all") is True
    assert inventory.keep(-1, "negative") and not inventory.keep(-1, "positive")


def test_historical_prices():
    current = {1: 120.0, 2: 50.0, 3: 70.0}
    # after the cutoff: item 1 changed 100 -> 110 -> 120, item 3 changed 65 -> 70
    later = [(1, 100.0), (3, 65.0), (1, 110.0)]
    p = inventory.historical_prices(current, later)
    assert p == {1: 100.0, 2: 50.0, 3: 65.0}
    assert inventory.historical_prices({}, [(9, 5.0)]) == {9: 5.0}


def test_counterparties_mixed_signs_and_identities():
    names = {1: "A", 2: "B", 3: "C"}
    accrued = {1: (100.0, 300.0), 2: (50.0, 50.0)}
    paid = {1: (40.0, 400.0), 2: (80.0, 80.0), 3: (0.0, 10.0)}
    cust = {r["id"]: r for r in financial.counterparty_rows(names, accrued, paid, customer=True)}
    assert (cust[1]["open"], cust[1]["close"]) == (60.0, -100.0)
    assert (cust[2]["open"], cust[2]["close"]) == (-30.0, -30.0)
    assert cust[3]["close"] == -10.0
    ven = {r["id"]: r for r in financial.counterparty_rows(names, accrued, paid, customer=False)}
    assert (ven[1]["open"], ven[1]["close"]) == (-60.0, 100.0)
    for r in list(cust.values()) + list(ven.values()):
        assert r["diff"] == pytest.approx(r["close"] - r["open"])
        assert r["diff"] == pytest.approx((r["goods"] - r["paid"]) * (1 if r in cust.values() else -1))
    s = financial.split(list(cust.values()))
    assert s["pos"] == (60.0, 0.0) and s["neg"] == (-30.0, -140.0)
    assert s["net"][0] == pytest.approx(s["pos"][0] + s["neg"][0])
    assert s["net"][1] == pytest.approx(s["pos"][1] + s["neg"][1])
    assert len(financial.filter_rows(list(cust.values()), "negative")) == 3
    assert len(financial.filter_rows(list(cust.values()), "positive")) == 0


def test_summary_totals_identity():
    cust = financial.counterparty_rows({}, {1: (100.0, 10.0), 2: (0.0, 5.0)}, {2: (30.0, 30.0)}, customer=True)
    ven = financial.counterparty_rows({}, {1: (500.0, 900.0)}, {1: (600.0, 700.0), 2: (0.0, 50.0)}, customer=False)
    rows, total = financial.build_summary((1000.0, 1200.0), [("cash", 10.0, 20.0), ("bank", 5.0, -5.0)], cust, ven)
    main = [r for r in rows if r["kind"] == "main"]
    assert total["open"] == pytest.approx(sum(r["open"] for r in main))
    assert total["close"] == pytest.approx(sum(r["close"] for r in main))
    assert total["diff"] == pytest.approx(total["close"] - total["open"])
    assert total["diff"] == pytest.approx(sum(r["diff"] for r in main))
    for r in rows:
        if r["kind"] != "header":
            assert r["diff"] == pytest.approx(r["close"] - r["open"])
    subs = [r for r in rows if r["kind"] == "sub"]
    assert len(subs) == 4 and not any(r["in_total"] for r in subs)
    assert total["open"] == pytest.approx(1000 + 15 + (100 - 30) + (100 + 0))


def test_cutoffs():
    o, c = financial.cutoffs(D1, D2)
    assert o == datetime(2026, 12, 10, 0, 0, 0) and c == datetime(2026, 12, 11, 23, 59, 59)


class FakeDs:
    def __init__(self, rows):
        self.ops = {7: rows}
        self.goods = {7: dict(code=1, name="X", unit="шт", group=1, deleted=False)}


def test_sales_by_item():
    rows = [op(PURCHASE, 10, D1, cost=100), op(SALE, 3, D1, cost=100, price=150, doc=11),
            op(CUSTOMER_RETURN, 1, D2, cost=100, price=150, doc=12), op(SALE, 2, date(2026, 12, 20), cost=1, price=1)]
    out = sales.by_item(FakeDs(rows), [7], D1, D2, None, {})
    r = out[0]
    assert (r["sale_q"], r["ret_q"], r["net_q"]) == (3, 1, 2)
    assert r["net_rev"] == pytest.approx(300) and r["net_cogs"] == pytest.approx(200)
    assert r["gross_profit"] == pytest.approx(100) and r["margin_pct"] == pytest.approx(100 / 3)
    only_doc = sales.by_item(FakeDs(rows), [7], D1, D2, {12}, {})[0]
    assert only_doc["net_rev"] == pytest.approx(-150) and only_doc["sale_q"] == 0
    recalced = sales.by_item(FakeDs(rows), [7], D1, D2, None, {rows[1].id: 90.0})[0]
    assert recalced["sale_cogs"] == pytest.approx(270)


def test_operations_filters_and_totals():
    rows = [op(PURCHASE, 10, D1, time(9, 0), cost=100, doc=5), op(SALE, 3, D2, time(8, 0), cost=100, price=150, doc=11),
            op(SALE, 2, D1, time(12, 0), cost=100, price=150, doc=12), op(WRITEOFF, 1, D2, cost=100, doc=3),
            op(SALE, 9, date(2026, 12, 20), cost=1, price=1)]
    ds = FakeDs(rows)
    base = dict(start=D1, end=D2, types=list(ops.TYPE_NAMES), direction="all", doc=None)
    got = operations.select_ops(ds, [7], base)
    assert [o.id for _, o in got] == [rows[0].id, rows[2].id, rows[3].id, rows[1].id]
    totals, kpi = operations.summarize(got)
    assert totals["in_q"] == 10 and totals["out_q"] == 6
    assert totals["cost_sum"] == pytest.approx(1600) and totals["price_sum"] == pytest.approx(750)
    assert kpi["in_cost"] == pytest.approx(1000) and kpi["out_cost"] == pytest.approx(600)
    assert kpi["in_price"] == 0 and kpi["out_price"] == pytest.approx(750)
    assert kpi["by_type"]["Продажа"] == 2 and kpi["count"] == 4
    assert len(operations.select_ops(ds, [7], dict(base, direction="out"))) == 3
    assert len(operations.select_ops(ds, [7], dict(base, types=[SALE]))) == 2
    assert [o.id for _, o in operations.select_ops(ds, [7], dict(base, doc=11))] == [rows[1].id]
    assert [o.id for _, o in operations.select_ops(ds, [7], base, docs={(SALE, 12)})] == [rows[2].id]
    r = operations.build_rows(ds, got[:2], {(PURCHASE, 5): "Vendor"})
    assert r[0]["counterparty"] == "Vendor" and r[0]["in_q"] == 10 and r[0]["out_q"] is None
    assert r[1]["out_q"] == 2 and r[1]["time"] == "12:00:00" and r[1]["price_sum"] == pytest.approx(300)


# -------------------------------------------------------------- live database
def _db_ok():
    try:
        return "easytrade_db" in ops.databases()
    except Exception:
        return False


live = pytest.mark.skipif(not _db_ok(), reason="easytrade_db not reachable")


@pytest.fixture(scope="module")
def ds():
    return ops.get_dataset("easytrade_db", 1)


@live
def test_live_sales_by_day(ds):
    p = dict(view="day", start=date(2026, 12, 10), end=date(2026, 12, 14), object_id=1, codes=set(),
             customer=None, status=None, use_new=False, include_deleted=False)
    rows, totals = sales.calculate(ds, p)
    d = {r["date"]: r for r in rows}
    expected = {
        date(2026, 12, 10): (199442422, 194993625, 4448797, 493106),
        date(2026, 12, 11): (142776420, 137540693, 5235727, 3391624),
        date(2026, 12, 14): (329138515, 319665347, 9473168, 2493407),
    }
    for day, (rev, cogs, gp, exp) in expected.items():
        r = d[day]
        assert round(r["net_rev"]) == rev
        assert round(r["net_cogs"]) == cogs
        assert round(r["gross_profit"]) == gp
        assert round(r["expenses"]) == exp
        assert r["receipts"] > 0
    assert round(d[date(2026, 12, 10)]["net_profit"]) == 3955691
    assert totals["net_rev"] == pytest.approx(sum(r["net_rev"] for r in rows))


@live
def test_live_sales_views_consistent(ds):
    base = dict(start=date(2026, 12, 14), end=date(2026, 12, 14), object_id=1, codes=set(), customer=None,
                status=None, use_new=False, include_deleted=True)
    _, item = sales.calculate(ds, dict(base, view="item"))
    _, day = sales.calculate(ds, dict(base, view="day"))
    _, rec = sales.calculate(ds, dict(base, view="receipt"))
    assert item["net_rev"] == pytest.approx(day["net_rev"], abs=1)
    assert item["gross_profit"] == pytest.approx(day["gross_profit"], abs=1)
    assert rec["amount"] == pytest.approx(item["net_rev"], rel=1e-3)
    assert rec["debt"] == pytest.approx(rec["amount"] - rec["paid"])
    assert rec["profit"] == pytest.approx(rec["amount"] - rec["cogs"])


@live
def test_live_operations_match_osv(ds):
    start, end = date(2026, 12, 10), date(2026, 12, 14)
    p = dict(start=start, end=end, object_id=1, codes=set(), types=list(ops.TYPE_NAMES), direction="all", doc=None,
             customer=None, vendor=None, include_deleted=True)
    matched, totals, kpi = operations.calculate(ds, p)
    net = {}
    for gid, o in matched:
        net[ds.goods[gid]["code"]] = net.get(ds.goods[gid]["code"], 0.0) + (o.qty if o.positive else -o.qty)
    osv_rows, _ = osv.calculate(ds, start, end, include_deleted=True)
    expected = {r["code"]: r["close_q"] - r["open_q"] for r in osv_rows}
    bad = [c for c in expected.keys() | net.keys() if abs(expected.get(c, 0.0) - net.get(c, 0.0)) > 1e-4]
    assert not bad, bad[:10]
    assert kpi["count"] == len(matched) > 0
    shown = operations.rows(ds, matched[:200])
    assert len(shown) == 200 and any(r["counterparty"] for r in shown)


@live
def test_live_financial(ds):
    r = financial.calculate(ds, date(2026, 12, 11), date(2026, 12, 14))
    rows = {x["title"]: x for x in r["summary"] if x["kind"] != "header"}
    main = rows["Основной счет (безнал. / карта)"]
    extra = rows["Дополнительный счет (касса / наличные)"]
    cust = rows["Взаиморасчёты с покупателями (чистое сальдо)"]
    ven = rows["Взаиморасчёты с поставщиками (чистое сальдо)"]
    assert main["open"] == pytest.approx(200000) and main["close"] == pytest.approx(6000000)
    assert extra["open"] == pytest.approx(11514615.998) and extra["close"] == pytest.approx(21440783.998)
    assert round(cust["open"]) == 1315558995 and round(cust["close"]) == 1188751275
    assert round(ven["open"]) == 139648994 and round(ven["close"]) == 397337897
    for x in rows.values():
        assert x["diff"] == pytest.approx(x["close"] - x["open"])
    t = r["total"]
    counted = [x for x in rows.values() if x["in_total"]]
    assert t["open"] == pytest.approx(sum(x["open"] for x in counted))
    assert t["close"] == pytest.approx(sum(x["close"] for x in counted))
    assert t["diff"] == pytest.approx(t["close"] - t["open"])
    assert r["customers_total"]["open"] == pytest.approx(cust["open"])
    assert r["customers_total"]["close"] == pytest.approx(cust["close"])
    assert r["vendors_total"]["close"] == pytest.approx(ven["close"])
    pos = rows["  в т.ч. нам должны поставщики (+)"]
    neg = rows["  в т.ч. мы должны поставщикам (−)"]
    assert pos["close"] + neg["close"] == pytest.approx(ven["close"])


def test_inventory_does_not_use_remainders_table():
    src = Path(inventory.__file__).read_text(encoding="utf-8")
    code = re.sub(r'"""[\s\S]*?"""', "", src)
    assert "dir_good_remainders" not in code


@live
def test_live_inventory_matches_operations(ds):
    from app import db
    cut_d, cut_t = date(2026, 12, 14), time(12, 0, 0)
    prices = inventory.load_prices("easytrade_db", datetime.combine(cut_d, cut_t))
    rows, totals, kpi = inventory.calculate(ds, prices, cut_d, cut_t, stock_filter="all", include_deleted=True)
    got = {r["code"]: r["qty"] for r in rows}
    conn = db.connect("easytrade_db")
    try:
        with conn.cursor() as cur:
            cur.execute("""
                SELECT g.gd_code code, SUM(IF(o.opr_positive = 1, o.opr_quantity, -o.opr_quantity)) q
                FROM operations o JOIN dir_goods g ON g.gd_id = o.opr_good
                LEFT JOIN doc_purchases d ON d.pur_id = o.opr_document AND o.opr_type = 1
                WHERE o.opr_performed = 1 AND o.opr_object = 1
                  AND (o.opr_type <> 1 OR (d.pur_id IS NOT NULL AND d.pur_deleted = 0 AND d.pur_deleted_mark = 0))
                  AND (o.opr_date < %s OR (o.opr_date = %s AND o.opr_time <= %s))
                GROUP BY g.gd_id""", (cut_d, cut_d, cut_t))
            expected = {r["code"]: float(r["q"]) for r in cur.fetchall()}
    finally:
        conn.close()
    bad = [c for c, q in expected.items() if abs(got.get(c, 0.0) - q) > 1e-4]
    assert not bad, bad[:10]
    assert kpi["cost_sum"] == pytest.approx(kpi["pos_cost_sum"] + kpi["neg_cost_sum"])
    assert totals["markup_sum"] == pytest.approx(totals["retail_sum"] - totals["cost_sum"])
