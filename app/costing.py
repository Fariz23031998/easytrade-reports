"""Moving average cost engine shared by the ОСВ report and the recalculation.

Operations of one (good, object) are replayed in posting order (opr_id) from the very
first one. Rules:

* Purchase (1) and Занесение (4) keep their own cost. Average: own cost when the stock
  before is <= 0, otherwise (stock*avg + qty*cost) / (stock + qty).
* Customer return (6): by default keeps its stored cost and is blended like a purchase
  (this is what EasyTrade does: 2,435 of 2,628 dir_avg_cost rows match this way against
  2,397 when returns are valued at the current average). return_at_avg=True values them
  at the current average instead (stored cost while there is no average yet); the
  recalculation (and the "recalculated cost" previews) use it, so customer returns are
  re-costed too.
* Sale (2), write-off (3), vendor return (5) and any other outgoing operation: current average.
* Negative stock correction (correct_negative=True): the part of an outgoing operation
  that takes the stock below zero is queued (FIFO). When a purchase / Занесение arrives
  while the stock is negative, the queued quantity it covers is re-costed at that
  incoming cost. A customer return at negative stock covers queued quantity without
  re-costing it. Quantity that is never covered keeps the average of its moment.
* Both currencies (oap_cost and oap_cost_cur) are computed in the same pass.
"""

from collections import deque
from dataclasses import dataclass

from .ops import CUSTOMER_RETURN, ENTERED, PURCHASE

EPS = 1e-9
OWN_COST_TYPES = (PURCHASE, ENTERED)


@dataclass(slots=True)
class Result:
    cost: list        # new unit cost per operation (base currency)
    cost_cur: list    # new unit cost per operation (document currency)
    avg_after: list   # moving average after each operation
    avg_cur_after: list
    stock_after: list
    avg: float        # final average
    avg_cur: float
    stock: float


def blend(stock, avg, qty, cost):
    if stock <= EPS:
        return cost
    return (stock * avg + qty * cost) / (stock + qty)


def run(ops, correct_negative=True, return_at_avg=False):
    n = len(ops)
    cost = [0.0] * n
    cost_cur = [0.0] * n
    avg_after = [0.0] * n
    avg_cur_after = [0.0] * n
    stock_after = [0.0] * n

    # per outgoing op: [base part value, cur part value] accumulated as quantity is costed
    val = [None] * n
    queue = deque()  # [op index, uncovered qty, provisional unit cost, provisional unit cost cur]

    stock = avg = avg_c = 0.0
    for i, op in enumerate(ops):
        q = op.qty
        if op.positive:
            if op.type in OWN_COST_TYPES or (op.type == CUSTOMER_RETURN and (not return_at_avg or avg <= EPS)):
                c, cc = op.cost, op.cost_cur
            else:
                c, cc = avg, avg_c
            cost[i], cost_cur[i] = c, cc

            if correct_negative and stock < -EPS and queue:
                cover = min(q, -stock)
                recost = op.type in OWN_COST_TYPES
                while cover > EPS and queue:
                    item = queue[0]
                    take = min(cover, item[1])
                    if recost:
                        v = val[item[0]]
                        v[0] += take * (c - item[2])
                        v[1] += take * (cc - item[3])
                    item[1] -= take
                    cover -= take
                    if item[1] <= EPS:
                        queue.popleft()

            avg = blend(stock, avg, q, c)
            avg_c = blend(stock, avg_c, q, cc)
            stock += q
        else:
            cost[i], cost_cur[i] = avg, avg_c
            if correct_negative:
                val[i] = [q * avg, q * avg_c]
                neg = q - max(stock, 0.0)
                if neg > EPS:
                    queue.append([i, min(neg, q), avg, avg_c])
            stock -= q
        avg_after[i], avg_cur_after[i], stock_after[i] = avg, avg_c, stock

    if correct_negative:
        for i, v in enumerate(val):
            if v is not None and ops[i].qty > EPS:
                cost[i] = v[0] / ops[i].qty
                cost_cur[i] = v[1] / ops[i].qty

    return Result(cost, cost_cur, avg_after, avg_cur_after, stock_after, avg, avg_c, stock)
