"""Compares the engine (negative-stock correction off) with the costs EasyTrade stored.

    python tests\\compat_check.py [database] [object]
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import costing, db, ops  # noqa: E402

database = sys.argv[1] if len(sys.argv) > 1 else db.settings()["database"]
obj = int(sys.argv[2]) if len(sys.argv) > 2 else 1
t = time.time()
ds = ops.load(database, obj)
print(f"loaded {sum(map(len, ds.ops.values()))} ops, {len(ds.ops)} goods in {time.time() - t:.1f}s")


def same(a, b):
    return abs(a - b) <= max(0.01, abs(b) * 1e-6)


for return_at_avg in (True, False):
    for correct in (False, True):
        t = time.time()
        sale_n = sale_ok = avg_n = avg_ok = 0
        for gid, rows in ds.ops.items():
            r = costing.run(rows, correct_negative=correct, return_at_avg=return_at_avg)
            for i, o in enumerate(rows):
                if o.type == ops.SALE:
                    sale_n += 1
                    sale_ok += same(r.cost[i], o.cost)
            st = ds.stored_avg.get(gid)
            if st:
                avg_n += 1
                avg_ok += same(r.avg, st[0])
        print(f"return_at_avg={return_at_avg!s:5} correct_negative={correct!s:5}: "
              f"sale cost match {sale_ok}/{sale_n} ({sale_ok / sale_n:.1%}), "
              f"dir_avg_cost match {avg_ok}/{avg_n} ({avg_ok / avg_n:.1%})  [{time.time() - t:.1f}s]")
