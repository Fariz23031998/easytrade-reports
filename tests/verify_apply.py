"""Checks a recalculation applied to a test copy against the live database.

    python tests\\verify_apply.py [live_db] [test_db] [date_from] [date_to]
"""

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, ops, osv, recalc  # noqa: E402

live = sys.argv[1] if len(sys.argv) > 1 else "easytrade_db"
test = sys.argv[2] if len(sys.argv) > 2 else "easytrade_db_test"
start = date.fromisoformat(sys.argv[3]) if len(sys.argv) > 3 else date(2026, 12, 1)
end = date.fromisoformat(sys.argv[4]) if len(sys.argv) > 4 else date(2026, 12, 22)

for name in (live, test):
    c = db.connect(name)
    with c.cursor() as cur:
        cur.execute("SELECT MAX(oap_last_update) m, SUM(oap_cost) s FROM operations_additional_prop")
        r = cur.fetchone()
        print(f"{name:20} MAX(oap_last_update) {r['m']}  SUM(oap_cost) {r['s']:,.2f}")
    c.close()

pv = recalc.build_preview(test, 1, "all", None, None, set(), None)
print(f"new preview on {test}: operations to change {pv.totals['operations']}, dir_avg_cost {pv.totals['avg_changes']}")

_, t_live = osv.calculate(ops.get_dataset(live, 1), start, end, use_new=True)
_, t_test = osv.calculate(ops.get_dataset(test, 1), start, end, use_new=False)
for k in ("open_v", "close_v", "cogs", "wo_v", "vr_v", "profit", "check"):
    print(f"{k:8} live (recalculated, not saved) {t_live[k]:>18,.2f}   test (stored after apply) {t_test[k]:>18,.2f}")
