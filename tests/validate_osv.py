"""Compares app.osv with an ОСВ exported from EasyTrade (HTML .xls).

    python tests\\validate_osv.py "C:\\Program Files (x86)\\EasyTrade\\ОСВ.xls" 2026-12-01 2026-12-22
"""

import html
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db, ops, osv  # noqa: E402

path = sys.argv[1] if len(sys.argv) > 1 else r"C:\Program Files (x86)\EasyTrade\ОСВ.xls"
start = date.fromisoformat(sys.argv[2]) if len(sys.argv) > 2 else date(2026, 12, 1)
end = date.fromisoformat(sys.argv[3]) if len(sys.argv) > 3 else date(2026, 12, 22)

raw = open(path, "rb").read()
for enc in ("utf-8", "cp1251"):
    try:
        txt = raw.decode(enc)
        break
    except UnicodeDecodeError:
        pass
rows = []
for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", txt, re.S | re.I):
    cells = re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S | re.I)
    rows.append([html.unescape(re.sub(r"<[^>]+>", "", c)).replace("\xa0", " ").strip() for c in cells])
hdr = rows[0]


def num(s):
    try:
        return float(s.replace(" ", "").replace(",", "."))
    except ValueError:
        return 0.0


rep = {}
for r in rows[1:]:
    if len(r) < 2 or not r[1].isdigit():
        continue
    rep[int(r[1])] = {h: (r[i] if h == "Наименование" else num(r[i])) for i, h in enumerate(hdr) if h}

ds = ops.get_dataset(db.settings()["database"], 1)
mine, totals = osv.calculate(ds, start, end)
mine = {r["code"]: r for r in mine}

PAIRS = [  # report column, my column, tolerance
    ("Нач. кол-во", "open_q", 1e-6), ("Кон. кол-во", "close_q", 1e-6),
    ("Закупленное кол-во", "pur_q", 1e-6), ("Сумма себестоим. закупок", "pur_v", 1),
    ("Кол-во проданных", "sale_q", 1e-6), ("Сумма продаж", "revenue", 1),
    ("Сумма себестоим. продаж", "cogs", 1),
    ("Кол-во возвращенных", "ret_q", 1e-6), ("Сумма возвратов", "ret_amount", 1),
    ("Сумма себестоим. возвратов", "ret_v", 1),
    ("Кол-во списанных", "wo_q", 1e-6), ("Кол-во занесенных", "ent_q", 1e-6),
    ("Возвр. поставщ. кол-во", "vr_q", 1e-6),
]
cnt, ex = Counter(), {}
for code in rep.keys() | mine.keys():
    a, b = rep.get(code, {}), mine.get(code, {})
    for rc, mc, tol in PAIRS:
        if abs(a.get(rc, 0.0) - b.get(mc, 0.0)) > tol:
            cnt[rc] += 1
            ex.setdefault(rc, (code, a.get(rc), b.get(mc)))
print(f"goods: report {len(rep)}, app {len(mine)}")
for rc, _, _ in PAIRS:
    print(f"  {rc:30} differences: {cnt[rc]}" + (f"   e.g. {ex[rc]}" if rc in ex else ""))
for label, rc, mc in (("opening value", "Сумма себестоим. на нач. периода", "open_v"),
                      ("closing value", "Сумма себестоим. на кон. периода", "close_v")):
    print(f"{label:14} report {sum(d.get(rc, 0) for d in rep.values()):>18,.0f}   app {totals[mc]:>18,.0f}")
print(f"roll-forward check total {totals['check']:,.0f}  (sum of per-good opening+in-out-closing)")
_, t2 = osv.calculate(ds, start, end, use_new=True)
print(f"with recalculated costs: COGS {t2['cogs']:,.0f} (stored {totals['cogs']:,.0f}), "
      f"roll-forward check {t2['check']:,.0f}")
