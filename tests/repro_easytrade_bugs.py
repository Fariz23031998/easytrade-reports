"""Reproduces EasyTrade's average cost and stock-table bugs on a test copy of the database.

    python tools.py clone-test-db
    python tests\\repro_easytrade_bugs.py [easytrade_db_test]

The clone has the triggers but not the stored procedures, so they are copied from easytrade_db
(read-only there) into the test database first. Each scenario runs in its own transaction and is
rolled back, so the test database is left unchanged as well. See
docs/easytrade-cost-and-report-flaws.md, section 7.
"""

import re
import sys
from datetime import date, datetime, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import db  # noqa: E402

SOURCE = "easytrade_db"
TARGET = sys.argv[1] if len(sys.argv) > 1 else "easytrade_db_test"
if TARGET == SOURCE or not TARGET.startswith("easytrade_db_"):
    sys.exit("refusing to run outside a separate easytrade_db_* test database")

ROUTINES = ("count_avr_cost", "PerformPurchaseDocument", "create_operation", "edit_operation")
OBJ = 1
PURCHASE, SALE = 1, 2
# products without any operations, avg cost or stock row in the clone
GOODS = [2575, 2536, 2449, 2447, 2350, 2288, 1932]


def install_routines(target):
    src = db.connect(SOURCE)
    dst = db.connect(target)
    try:
        with src.cursor() as s, dst.cursor() as d:
            for name in ROUTINES:
                d.execute("SELECT COUNT(*) n FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA = %s "
                          "AND ROUTINE_NAME = %s", (target, name))
                if d.fetchone()["n"]:
                    continue
                s.execute(f"SHOW CREATE PROCEDURE `{name}`")
                body = s.fetchone()["Create Procedure"]
                d.execute(re.sub(r"DEFINER=`[^`]*`@`[^`]*`\s*", "", body, count=1))
                print(f"installed {name} into {target}")
    finally:
        src.close()
        dst.close()


class Shop:
    """What the EasyTrade client does, expressed through its own stored procedures."""

    def __init__(self, cur):
        self.cur = cur
        cur.execute("SELECT MAX(pur_id) m FROM doc_purchases")
        self.next_doc = cur.fetchone()["m"] + 1000
        self.next_sale = 900000

    def check_clean(self, good):
        self.cur.execute("SELECT (SELECT COUNT(*) FROM operations WHERE opr_good = %s) o, "
                         "(SELECT COUNT(*) FROM dir_avg_cost WHERE avgc_good = %s) a, "
                         "(SELECT COUNT(*) FROM dir_good_remainders WHERE objbl_good = %s) r", (good, good, good))
        r = self.cur.fetchone()
        if r["o"] or r["a"] or r["r"]:
            raise RuntimeError(f"product {good} already has data in the test database: {r}")

    def purchase(self, lines, created, post=True):
        """lines: [(good, qty, cost)]. Creates an unposted purchase and posts it (like pressing «Провести»)."""
        doc = self.next_doc
        self.next_doc += 1
        self.cur.execute("INSERT INTO doc_purchases (pur_id, pur_vendor, pur_note, pur_object, pur_performed, "
                         "pur_autor0, pur_date0, pur_autor1, pur_date1) "
                         "VALUES (%s, 0, 'repro', %s, 0, 1, %s, 0, '0000-00-00 00:00:00')", (doc, OBJ, created))
        for good, qty, cost in lines:
            self.cur.execute("CALL create_operation(%s,%s,%s,%s,%s,%s,%s,1,0,0,0,0,%s,%s,1,1)",
                             (good, qty, created.date(), created.time(), OBJ, doc, PURCHASE, cost, cost))
        if post:
            self.toggle(doc)
        return doc

    def toggle(self, doc):
        """PerformPurchaseDocument posts an unposted purchase and unposts a posted one."""
        self.cur.execute("CALL PerformPurchaseDocument(%s)", (doc,))

    def sale(self, good, qty, day):
        """A sale stores the current dir_avg_cost as its cost (0 if there is none)."""
        cost = self.avg(good)
        self.cur.execute("CALL create_operation(%s,%s,%s,%s,%s,%s,%s,0,0,0,1,0,%s,%s,1,1)",
                         (good, qty, day, time(12), OBJ, self.next_sale, SALE, cost, cost))
        self.next_sale += 1
        return cost

    def avg(self, good):
        self.cur.execute("SELECT avgc_value FROM dir_avg_cost WHERE avgc_good = %s AND avgc_object = %s",
                         (good, OBJ))
        r = self.cur.fetchone()
        return float(r["avgc_value"]) if r else 0.0

    def stock(self, good):
        self.cur.execute("SELECT IFNULL(SUM(IF(opr_positive = 1, opr_quantity, -opr_quantity)), 0) q "
                         "FROM operations WHERE opr_good = %s AND opr_object = %s AND opr_performed = 1", (good, OBJ))
        return float(self.cur.fetchone()["q"])

    def remainder(self, good):
        self.cur.execute("SELECT objbl_quantity q FROM dir_good_remainders WHERE objbl_good = %s "
                         "AND objbl_object = %s", (good, OBJ))
        r = self.cur.fetchone()
        return float(r["q"]) if r else None


def scenario(title):
    def wrap(fn):
        fn.title = title
        return fn
    return wrap


@scenario("1. Unposting and reposting a purchase breaks the average")
def unpost_repost(shop, g):
    shop.purchase([(g, 10, 100)], datetime(2026, 12, 1, 9))
    b = shop.purchase([(g, 10, 200)], datetime(2026, 12, 2, 9))
    print(f"   after purchases 10@100 and 10@200: avg {shop.avg(g):g} (expected 150)")
    shop.sale(g, 10, date(2026, 12, 3))
    print(f"   sold 10: stock {shop.stock(g):g}, avg {shop.avg(g):g} (expected 150)")
    shop.toggle(b)
    print(f"   unposted the 10@200 purchase: stock {shop.stock(g):g}, avg {shop.avg(g):g} "
          f"(division by zero -> 0)")
    c = shop.sale(g, 1, date(2026, 12, 4))
    print(f"   a sale made now is costed at {c:g}")
    shop.toggle(b)
    print(f"   reposted the same purchase unchanged: avg {shop.avg(g):g} "
          f"(expected 150, as before the unpost/repost)")


@scenario("2. Same product on two lines of one purchase")
def two_lines(shop, g):
    shop.purchase([(g, 10, 100), (g, 10, 200)], datetime(2026, 12, 1, 9))
    print(f"   one purchase with lines 10@100 and 10@200: stock {shop.stock(g):g}, avg {shop.avg(g):g} "
          f"(expected 150)")


@scenario("3. Sales at negative stock are never re-costed")
def negative_stock(shop, g):
    shop.purchase([(g, 10, 100)], datetime(2026, 12, 1, 9))
    c = shop.sale(g, 15, date(2026, 12, 2))
    print(f"   sold 15 with stock 10: all 15 costed at {c:g}, stock {shop.stock(g):g}")
    shop.purchase([(g, 10, 300)], datetime(2026, 12, 3, 9))
    print(f"   purchase 10@300 arrives: avg {shop.avg(g):g}, stock {shop.stock(g):g}")
    print("   the 5 units sold short keep cost 100 although they came from the 300 purchase: "
          "cost of sales understated by 5 x 200 = 1000")


@scenario("4. A backdated purchase does not re-cost later sales")
def backdated(shop, g):
    shop.purchase([(g, 10, 100)], datetime(2026, 12, 1, 9))
    c = shop.sale(g, 10, date(2026, 12, 10))
    print(f"   10.12: sold 10 at cost {c:g}")
    shop.purchase([(g, 10, 300)], datetime(2026, 12, 5, 9))
    print(f"   then entered a purchase 10@300 dated 05.12: avg {shop.avg(g):g}; the 10.12 sale keeps cost {c:g}")
    print("   by date order the 10.12 sale should cost (10x100 + 10x300) / 20 = 200, "
          "and the 10 units left should be valued at 200, not 300")


@scenario("5. Editing a posted purchase line changes neither the average nor dir_good_remainders")
def edit_line(shop, g):
    doc = shop.purchase([(g, 10, 100)], datetime(2026, 12, 1, 9))
    shop.cur.execute("SELECT o.opr_id, p.oap_id FROM operations o JOIN operations_additional_prop p "
                     "ON p.oap_operation = o.opr_id WHERE o.opr_document = %s AND o.opr_type = 1", (doc,))
    r = shop.cur.fetchone()
    shop.cur.execute("CALL edit_operation(%s,%s,%s,20,50,'',NULL,1,50)", (r["opr_id"], r["oap_id"], g))
    print(f"   posted 10@100, then edited the line to 20@50: avg {shop.avg(g):g} (expected 50), "
          f"stock by operations {shop.stock(g):g}, dir_good_remainders {shop.remainder(g):g} (expected 20)")


@scenario("6. First outgoing operation adds instead of subtracting in dir_good_remainders")
def first_outgoing(shop, g):
    shop.sale(g, 3, date(2026, 12, 1))
    print(f"   sold 3 of a product that has no stock row yet: stock by operations {shop.stock(g):g}, "
          f"dir_good_remainders {shop.remainder(g):g} (expected -3)")


@scenario("7. Posting does not record the posting date")
def posting_date(shop, g):
    doc = shop.purchase([(g, 5, 100)], datetime(2026, 12, 1, 9), post=False)
    shop.toggle(doc)
    shop.cur.execute("SELECT pur_date0, pur_date1, pur_performed FROM doc_purchases WHERE pur_id = %s", (doc,))
    d = shop.cur.fetchone()
    shop.cur.execute("SELECT opr_date, opr_time FROM operations WHERE opr_document = %s AND opr_type = 1", (doc,))
    o = shop.cur.fetchone()
    print(f"   created 01.12 09:00 and posted today ({date.today():%d.%m}): pur_performed {d['pur_performed']}, "
          f"pur_date1 {d['pur_date1']}, operation dated {o['opr_date']} {o['opr_time']}")


def main():
    install_routines(TARGET)
    conn = db.connect(TARGET, autocommit=False)
    try:
        with conn.cursor() as cur:
            for fn, g in zip((unpost_repost, two_lines, negative_stock, backdated, edit_line, first_outgoing,
                              posting_date), GOODS):
                print(fn.title)
                shop = Shop(cur)
                shop.check_clean(g)
                try:
                    fn(shop, g)
                finally:
                    conn.rollback()
                print()
    finally:
        conn.rollback()
        conn.close()
    print(f"all scenarios rolled back; {TARGET} is unchanged")


if __name__ == "__main__":
    main()
