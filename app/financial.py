"""Financial report: inventory, money accounts and counterparty balances at the start
of date_from (before 00:00) and at the end of date_to (23:59:59), plus the difference.

Sign conventions:
* customers: + customer owes us (receivable), - we owe the customer (advance / overpayment);
  balance = accrued (sales - returns at oap_price1) - net payments received.
* vendors: + vendor owes us (prepayment), - we owe the vendor (payable);
  balance = net payments made - (purchases - vendor returns) at oap_cost.
Inventory = sum of qty x moving average from operations (dir_good_remainders is not used).
Money accounts = doc_payments per dir_accounts_2 (doc_cash_operations is mirrored by account 2).
"""

from datetime import datetime, time

from . import costing, db, ops

ACCOUNT_LABELS = {1: "Основной счет (безнал. / карта)", 2: "Дополнительный счет (касса / наличные)",
                  3: "Бонусный счет"}
CP_FILTERS = {"nonzero": "ненулевые", "positive": "плюс (нам должны)", "negative": "минус (мы должны)", "all": "все"}
EPS = 1e-6
TRANSFER_TYPE = 10001

CUST_ACCRUED = """
    SELECT s.sls_customer k,
           SUM(IF(s.sls_datetime < %s, IF(o.opr_type = 2, 1, -1) * o.opr_quantity * p.oap_price1, 0)) o,
           SUM(IF(o.opr_type = 2, 1, -1) * o.opr_quantity * p.oap_price1) c
    FROM doc_sales s
    JOIN operations o ON o.opr_document = s.sls_id AND o.opr_type IN (2, 6) AND o.opr_performed = 1
    LEFT JOIN operations_additional_prop p ON p.oap_operation = o.opr_id
    WHERE s.sls_performed = 1 AND s.sls_deleted = 0 AND s.sls_deleted_mark = 0 AND s.sls_object = %s
      AND s.sls_customer > 0 AND s.sls_datetime <= %s
    GROUP BY 1
"""
CUST_PAID = """
    SELECT s.sls_customer k,
           SUM(IF(pm.pmt_datetime0 < %s, IF(pm.pmt_positive = 1, 1, -1) * pm.pmt_value, 0)) o,
           SUM(IF(pm.pmt_positive = 1, 1, -1) * pm.pmt_value) c
    FROM doc_sales s
    JOIN doc_payments pm ON pm.pmt_document = s.sls_id AND pm.pmt_operation_type IN (2, 6) AND pm.pmt_performed = 1
    WHERE s.sls_performed = 1 AND s.sls_deleted = 0 AND s.sls_deleted_mark = 0 AND s.sls_object = %s
      AND s.sls_customer > 0 AND pm.pmt_datetime0 <= %s
    GROUP BY 1
"""
VEN_PURCHASES = """
    SELECT d.pur_vendor k,
           SUM(IF(o.opr_date < %s, o.opr_quantity * p.oap_cost, 0)) o,
           SUM(o.opr_quantity * p.oap_cost) c
    FROM operations o
    JOIN doc_purchases d ON d.pur_id = o.opr_document
    LEFT JOIN operations_additional_prop p ON p.oap_operation = o.opr_id
    WHERE o.opr_type = 1 AND o.opr_performed = 1 AND d.pur_performed = 1 AND d.pur_deleted = 0
      AND d.pur_deleted_mark = 0 AND d.pur_object = %s AND o.opr_date <= %s
    GROUP BY 1
"""
VEN_RETURNS = """
    SELECT d.rtn_vendor k,
           SUM(IF(o.opr_date < %s, o.opr_quantity * p.oap_cost, 0)) o,
           SUM(o.opr_quantity * p.oap_cost) c
    FROM operations o
    JOIN doc_returns d ON d.rtn_id = o.opr_document
    LEFT JOIN operations_additional_prop p ON p.oap_operation = o.opr_id
    WHERE o.opr_type = 5 AND o.opr_performed = 1 AND d.rtn_performed = 1 AND d.rtn_deleted = 0
      AND d.rtn_deleted_mark = 0 AND d.rtn_object = %s AND o.opr_date <= %s
    GROUP BY 1
"""
# payments on draft (unperformed) purchases are advances and count too
VEN_PAID = """
    SELECT k, SUM(IF(dt < %s, v, 0)) o, SUM(v) c FROM (
        SELECT d.pur_vendor k, pm.pmt_datetime0 dt, IF(pm.pmt_positive = 0, 1, -1) * pm.pmt_value v
        FROM doc_payments pm JOIN doc_purchases d ON d.pur_id = pm.pmt_document
        WHERE pm.pmt_operation_type = 1 AND pm.pmt_performed = 1 AND d.pur_deleted = 0
          AND d.pur_deleted_mark = 0 AND d.pur_object = %s AND pm.pmt_datetime0 <= %s
        UNION ALL
        SELECT d.rtn_vendor k, pm.pmt_datetime0 dt, IF(pm.pmt_positive = 0, 1, -1) * pm.pmt_value v
        FROM doc_payments pm JOIN doc_returns d ON d.rtn_id = pm.pmt_document
        WHERE pm.pmt_operation_type = 5 AND pm.pmt_performed = 1 AND d.rtn_deleted = 0
          AND d.rtn_deleted_mark = 0 AND d.rtn_object = %s AND pm.pmt_datetime0 <= %s
    ) x GROUP BY 1
"""
ACCOUNTS = """
    SELECT a.acct2_id, a.acct2_name,
           SUM(IF(pm.pmt_datetime0 < %s, IF(pm.pmt_positive = 1, pm.pmt_value, -pm.pmt_value), 0)) o,
           SUM(IF(pm.pmt_datetime0 <= %s, IF(pm.pmt_positive = 1, pm.pmt_value, -pm.pmt_value), 0)) c
    FROM dir_accounts_2 a
    LEFT JOIN doc_payments pm ON pm.pmt_account = a.acct2_id AND pm.pmt_performed = 1
    WHERE a.acct2_deleted = 0
    GROUP BY a.acct2_id, a.acct2_name
    ORDER BY a.acct2_id
"""
PAYMENT_TYPES = """
    SELECT pm.pmt_operation_type k, t.oprt_name name, t.oprt_type kind,
           pm.pmt_account acc_id, a.acct2_name acc_name, COUNT(*) n,
           SUM(IF(pm.pmt_positive = 1, pm.pmt_value, 0)) inc,
           SUM(IF(pm.pmt_positive = 0, pm.pmt_value, 0)) outg
    FROM doc_payments pm
    LEFT JOIN operations_types t ON t.oprt_id = pm.pmt_operation_type
    LEFT JOIN dir_accounts_2 a ON a.acct2_id = pm.pmt_account
    WHERE pm.pmt_performed = 1 AND pm.pmt_datetime0 >= %s AND pm.pmt_datetime0 <= %s
    GROUP BY pm.pmt_operation_type, t.oprt_name, t.oprt_type, pm.pmt_account, a.acct2_name
    ORDER BY pm.pmt_operation_type, pm.pmt_account
"""

VENDOR_COLUMNS = [
    ("name", "Поставщик", "t"),
    ("open", "Сальдо", "m"),
    ("close", "Сальдо", "m"),
    ("diff", "Изменение", "m"),
    ("goods", "Получено товара (закупки − возвраты)", "m"),
    ("paid", "Оплачено (нетто)", "m"),
]
CUSTOMER_COLUMNS = [
    ("name", "Покупатель", "t"),
    ("open", "Сальдо", "m"),
    ("close", "Сальдо", "m"),
    ("diff", "Изменение", "m"),
    ("goods", "Отгружено (продажи − возвраты)", "m"),
    ("paid", "Получено оплат (нетто)", "m"),
]
PAYMENT_TYPE_COLUMNS = [
    ("code", "Код", "i"),
    ("name", "Тип операции", "t"),
    ("account", "Счёт", "t"),
    ("kind", "Статья", "t"),
    ("count", "Кол-во платежей", "i"),
    ("income", "Поступления", "m"),
    ("expense", "Выплаты", "m"),
    ("net", "Нетто (поступления − выплаты)", "m"),
]
SUMMARY_COLUMNS = [
    ("title", "Статья", "t"),
    ("open", "Сумма", "m"),
    ("close", "Сумма", "m"),
    ("diff", "Сумма", "m"),
]


def cutoffs(date_from, date_to):
    return datetime.combine(date_from, time(0, 0, 0)), datetime.combine(date_to, time(23, 59, 59))


def group_titles(date_from, date_to):
    return (f"На начало периода ({date_from:%d.%m.%Y} 00:00)",
            f"На конец периода ({date_to:%d.%m.%Y} 23:59:59)",
            "Изменение (Конец − Начало)")


def _map(cur, sql, args):
    cur.execute(sql, args)
    return {r["k"]: (float(r["o"] or 0), float(r["c"] or 0)) for r in cur.fetchall()}


def inventory_value(ds, date_from, date_to, include_deleted=False):
    """(opening, closing) inventory at moving average cost."""
    open_v = close_v = 0.0
    for gid in ops.select_goods(ds, None, None, include_deleted):
        rows = ds.ops.get(gid, [])
        ops_open = [o for o in rows if o.date < date_from]
        ops_close = [o for o in rows if o.date <= date_to]
        if ops_open:
            r = costing.run(ops_open)
            open_v += (round(r.stock, 6) + 0.0) * r.avg
        if ops_close:
            r = costing.run(ops_close)
            close_v += (round(r.stock, 6) + 0.0) * r.avg
    return open_v, close_v


def counterparty_rows(names, accrued, paid, customer):
    """accrued / paid: {id: (open, close)}. Customers: balance = accrued - paid;
    vendors (accrued = purchases - returns): balance = paid - accrued."""
    out = []
    for k in accrued.keys() | paid.keys():
        ao, ac = accrued.get(k, (0.0, 0.0))
        po, pc = paid.get(k, (0.0, 0.0))
        if customer:
            o, c = ao - po, ac - pc
        else:
            o, c = po - ao, pc - ac
        out.append(dict(id=k, name=names.get(k) or f"#{k}", open=o, close=c, diff=c - o,
                        goods=ac - ao, paid=pc - po))
    out.sort(key=lambda r: (r["name"] or "").lower())
    return out


def filter_rows(rows, cp_filter):
    if cp_filter == "positive":
        return [r for r in rows if r["close"] > EPS]
    if cp_filter == "negative":
        return [r for r in rows if r["close"] < -EPS]
    if cp_filter == "all":
        return list(rows)
    return [r for r in rows if abs(r["open"]) > EPS or abs(r["close"]) > EPS]


def cp_totals(rows):
    return {k: sum(r[k] for r in rows) for k in ("open", "close", "diff", "goods", "paid")}


def payment_type_rows(cur, open_dt, close_dt):
    cur.execute(PAYMENT_TYPES, (open_dt, close_dt))
    out = []
    for r in cur.fetchall():
        inc, outg = float(r["inc"] or 0), float(r["outg"] or 0)
        # oprt_type marks income / expense only for user items (>= 10002); lower codes are documents and transfers
        if r["k"] < 10000:
            kind = "Документ"
        elif r["k"] == TRANSFER_TYPE:
            kind = "Перевод"
        else:
            kind = {"1": "Доход", "0": "Расход"}.get(str(r["kind"]), "")
        account = ACCOUNT_LABELS.get(r["acc_id"]) or r["acc_name"] or f"#{r['acc_id']}"
        out.append(dict(code=r["k"], name=(r["name"] or "").strip() or f"#{r['k']}", account=account, kind=kind,
                        count=int(r["n"]), income=inc, expense=outg, net=inc - outg))
    return out


def payment_type_totals(rows):
    return {k: sum(r[k] for r in rows) for k in ("count", "income", "expense", "net")}


def split(rows):
    """Net, positive and negative parts at opening and closing."""
    def part(key, f):
        return sum(f(r[key], 0.0) for r in rows)
    return dict(net=(part("open", lambda v, _: v), part("close", lambda v, _: v)),
                pos=(part("open", max), part("close", max)),
                neg=(part("open", min), part("close", min)))


def line(title, o, c, kind="main", in_total=True):
    return dict(title=title, open=o, close=c, diff=c - o, kind=kind, in_total=in_total)


def build_summary(inv, accounts, customers, vendors):
    """inv: (open, close); accounts: [(title, open, close)]; customers / vendors: counterparty rows."""
    rows = [line("Товарные запасы на складе", *inv)]
    rows.append(dict(title="Денежные счета", kind="header"))
    for title, o, c in accounts:
        rows.append(line(title, o, c))
    cs, vs = split(customers), split(vendors)
    rows.append(dict(title="Взаиморасчёты", kind="header"))
    rows.append(line("Взаиморасчёты с покупателями (чистое сальдо)", *cs["net"]))
    rows.append(line("  в т.ч. нам должны покупатели (+)", *cs["pos"], kind="sub", in_total=False))
    rows.append(line("  в т.ч. мы должны покупателям (−)", *cs["neg"], kind="sub", in_total=False))
    rows.append(line("Взаиморасчёты с поставщиками (чистое сальдо)", *vs["net"]))
    rows.append(line("  в т.ч. нам должны поставщики (+)", *vs["pos"], kind="sub", in_total=False))
    rows.append(line("  в т.ч. мы должны поставщикам (−)", *vs["neg"], kind="sub", in_total=False))
    counted = [r for r in rows if r["kind"] != "header" and r["in_total"]]
    to, tc = sum(r["open"] for r in counted), sum(r["close"] for r in counted)
    total = line("ИТОГО активы и взаиморасчёты", to, tc, kind="total")
    return rows, total


def calculate(ds, date_from, date_to, include_deleted=False, cp_filter="nonzero"):
    open_dt, close_dt = cutoffs(date_from, date_to)
    obj = ds.object_id
    conn = db.connect(ds.database)
    try:
        with conn.cursor() as cur:
            cur.execute(ACCOUNTS, (open_dt, close_dt))
            accounts = [(ACCOUNT_LABELS.get(r["acct2_id"], r["acct2_name"]), float(r["o"] or 0), float(r["c"] or 0))
                        for r in cur.fetchall()]
            pay_types = payment_type_rows(cur, open_dt, close_dt)
            c_acc = _map(cur, CUST_ACCRUED, (open_dt, obj, close_dt))
            c_paid = _map(cur, CUST_PAID, (open_dt, obj, close_dt))
            v_pur = _map(cur, VEN_PURCHASES, (date_from, obj, date_to))
            v_ret = _map(cur, VEN_RETURNS, (date_from, obj, date_to))
            v_paid = _map(cur, VEN_PAID, (open_dt, obj, close_dt, obj, close_dt))
            cur.execute("SELECT cstm_id, cstm_name FROM dir_customers")
            c_names = {r["cstm_id"]: r["cstm_name"] for r in cur.fetchall()}
            cur.execute("SELECT ven_id, ven_company_name FROM dir_vendors")
            v_names = {r["ven_id"]: r["ven_company_name"] for r in cur.fetchall()}
    finally:
        conn.close()
    v_goods = {k: (v_pur.get(k, (0, 0))[0] - v_ret.get(k, (0, 0))[0], v_pur.get(k, (0, 0))[1] - v_ret.get(k, (0, 0))[1])
               for k in v_pur.keys() | v_ret.keys()}
    customers = counterparty_rows(c_names, c_acc, c_paid, customer=True)
    vendors = counterparty_rows(v_names, v_goods, v_paid, customer=False)
    inv = inventory_value(ds, date_from, date_to, include_deleted)
    summary, total = build_summary(inv, accounts, customers, vendors)
    c_shown, v_shown = filter_rows(customers, cp_filter), filter_rows(vendors, cp_filter)
    return dict(summary=summary, total=total, customers=c_shown, vendors=v_shown,
                customers_total=cp_totals(c_shown), vendors_total=cp_totals(v_shown),
                customers_all_total=cp_totals(customers), vendors_all_total=cp_totals(vendors),
                payment_types=pay_types, payment_types_total=payment_type_totals(pay_types),
                open_dt=open_dt, close_dt=close_dt)
