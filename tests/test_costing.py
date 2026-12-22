from datetime import date

import pytest

from app.costing import run
from app.ops import CUSTOMER_RETURN, ENTERED, Op, PURCHASE, SALE, WRITEOFF

D = date(2026, 12, 1)
_id = 0


def op(type_, qty, cost=0.0, cost_cur=None):
    global _id
    _id += 1
    positive = type_ in (PURCHASE, ENTERED, CUSTOMER_RETURN)
    return Op(_id, type_, D, qty, positive, cost, cost if cost_cur is None else cost_cur, 0.0)


def buy(q, c, cc=None):
    return op(PURCHASE, q, c, cc)


def sell(q, stored=0.0):
    return op(SALE, q, stored)


def test_normal_blend():
    r = run([buy(10, 100), sell(4), buy(6, 200), sell(5)])
    assert r.cost[1] == pytest.approx(100)
    assert r.avg_after[2] == pytest.approx((6 * 100 + 6 * 200) / 12)
    assert r.cost[3] == pytest.approx(150)
    assert r.stock == pytest.approx(7)
    assert r.avg == pytest.approx(150)


def test_reset_at_zero_stock():
    r = run([buy(5, 100), sell(5), buy(5, 300), sell(1)])
    assert r.avg_after[2] == pytest.approx(300)
    assert r.cost[3] == pytest.approx(300)


def test_negative_stock_covered_by_next_purchase():
    ops = [buy(5, 100), sell(8), buy(10, 200)]
    r = run(ops)
    # 5 at 100 from stock, 3 went negative and are covered by the purchase at 200
    assert r.cost[1] == pytest.approx((5 * 100 + 3 * 200) / 8)
    assert r.avg == pytest.approx(200)
    assert r.stock == pytest.approx(7)
    # EasyTrade-compatible mode keeps the provisional average
    r0 = run(ops, correct_negative=False)
    assert r0.cost[1] == pytest.approx(100)
    assert r0.avg == pytest.approx(200)


def test_sale_before_first_purchase():
    r = run([sell(2), sell(3), buy(10, 50)])
    assert r.cost[0] == pytest.approx(50)
    assert r.cost[1] == pytest.approx(50)
    assert r.avg == pytest.approx(50)
    assert run([sell(2), buy(10, 50)], correct_negative=False).cost[0] == 0


def test_partial_coverage_fifo():
    # stock goes to -6 (sale A -4, sale B -2); purchase of 5 covers A fully and 1 of B
    r = run([sell(4), sell(2), buy(5, 100), buy(10, 400)])
    assert r.cost[0] == pytest.approx(100)
    assert r.cost[1] == pytest.approx((1 * 100 + 1 * 400) / 2)
    # the purchase of 10 arrived at stock -1 -> average resets to its cost
    assert r.avg == pytest.approx(400)
    assert r.stock == pytest.approx(9)


def test_uncovered_keeps_provisional_avg():
    r = run([buy(2, 100), sell(5)])
    assert r.cost[1] == pytest.approx(100)
    assert r.stock == pytest.approx(-3)


def test_cost_cur_in_parallel():
    r = run([buy(10, 1000, 1), sell(12), buy(10, 2000, 2), sell(4)])
    assert r.cost_cur[1] == pytest.approx((10 * 1 + 2 * 2) / 12)
    assert r.cost[1] == pytest.approx((10 * 1000 + 2 * 2000) / 12)
    assert r.avg_cur == pytest.approx(2)
    assert r.cost_cur[3] == pytest.approx(2)


def test_entered_blends_like_purchase():
    r = run([buy(10, 100), op(ENTERED, 10, 300), op(WRITEOFF, 5)])
    assert r.avg == pytest.approx(200)
    assert r.cost[2] == pytest.approx(200)
    assert r.cost[1] == 300


def test_customer_return_blends_stored_cost():
    r = run([buy(10, 100), sell(5), op(CUSTOMER_RETURN, 5, 300)])
    assert r.cost[2] == 300
    assert r.avg == pytest.approx(200)
    r2 = run([buy(10, 100), sell(5), op(CUSTOMER_RETURN, 2, 999)], return_at_avg=True)
    assert r2.cost[2] == pytest.approx(100)
    assert r2.avg == pytest.approx(100)
    r3 = run([op(CUSTOMER_RETURN, 2, 70), buy(2, 130)], return_at_avg=True)
    assert r3.cost[0] == 70 and r3.avg == pytest.approx(100)


def test_customer_return_covers_queue_without_recost():
    # sale of 3 at stock 0 (avg 100), return of 3 covers it, next purchase does not re-cost it
    r = run([buy(1, 100), sell(1), sell(3), op(CUSTOMER_RETURN, 3, 100), buy(5, 500)])
    assert r.cost[2] == pytest.approx(100)
    assert r.avg == pytest.approx(500)
