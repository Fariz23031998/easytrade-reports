"""EasyTrade local reports web: ОСВ, inventory, sales, operations, financial report and cost recalculation.
Run with run.cmd (127.0.0.1:8000)."""

from datetime import date, datetime
from datetime import time as dt_time
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.templating import Jinja2Templates

from . import db, excel, financial, inventory, operations, ops, osv, recalc, sales
from .db import EXPORTS

XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"

app = FastAPI(title="EasyTrade reports")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
DEFAULT_DB = db.settings()["database"]


def fmt_num(v, digits=2):
    if v is None or v == "":
        return ""
    if isinstance(v, str):
        return v
    s = f"{v:,.{digits}f}".replace(",", " ")
    return "0" if s.lstrip("-").strip("0. ") == "" else s


templates.env.filters["num"] = fmt_num


def parse_date(s, default):
    if not s:
        return default
    for f in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    raise HTTPException(400, f"bad date: {s}")


def parse_time(s, default):
    if not s:
        return default
    for f in ("%H:%M:%S", "%H:%M"):
        try:
            return datetime.strptime(s, f).time()
        except ValueError:
            pass
    raise HTTPException(400, f"bad time: {s}")


def period(q):
    start = parse_date(q.get("date_from"), date(date.today().year, date.today().month, 1))
    end = parse_date(q.get("date_to"), date.today())
    if end < start:
        raise HTTPException(400, "date to is before date from")
    return start, end


def choice(value, options, default):
    return value if value in options else default


def group_set(p):
    return ops.group_with_children(ops.groups(p["database"]), p["group_id"]) if p["group_id"] else None


def xlsx_response(wb, name):
    out = EXPORTS / name
    wb.save(out)
    return FileResponse(out, filename=out.name, media_type=XLSX)


def check_db(name):
    name = name or DEFAULT_DB
    if name not in ops.databases():
        raise HTTPException(400, f"unknown database {name}")
    return name


def common(database):
    return dict(databases=ops.databases(), database=database, objects=ops.objects(database),
                groups=ops.groups(database), default_db=DEFAULT_DB)


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    status = {}
    try:
        conn = db.connect()
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION() v")
            status["version"] = cur.fetchone()["v"]
            cur.execute("SELECT COUNT(*) n, MAX(opr_date) d FROM operations WHERE opr_performed = 1")
            r = cur.fetchone()
            status["ops"], status["last_date"] = r["n"], r["d"]
        conn.close()
        status["ok"] = True
        status["databases"] = ops.databases()
    except Exception as e:  # shown on the page
        status["ok"], status["error"] = False, str(e)
    return templates.TemplateResponse(request, "index.html", dict(status=status, conn=db.describe()))


# ------------------------------------------------------------------------- ОСВ
def osv_params(q):
    database = check_db(q.get("database"))
    start = parse_date(q.get("date_from"), date(date.today().year, date.today().month, 1))
    end = parse_date(q.get("date_to"), date.today())
    if end < start:
        raise HTTPException(400, "date to is before date from")
    return dict(
        database=database, start=start, end=end, object_id=int(q.get("object") or 1),
        codes_text=q.get("codes", ""), codes=ops.parse_codes(q.get("codes")),
        group_id=int(q["group"]) if q.get("group") else None,
        use_new=q.get("use_new") == "1", include_deleted=q.get("include_deleted") == "1")


def osv_run(p):
    ds = ops.get_dataset(p["database"], p["object_id"])
    group_ids = ops.group_with_children(ops.groups(p["database"]), p["group_id"]) if p["group_id"] else None
    rows, totals = osv.calculate(ds, p["start"], p["end"], p["codes"], group_ids, p["use_new"], p["include_deleted"])
    return ds, rows, totals


@app.get("/osv", response_class=HTMLResponse)
def osv_page(request: Request):
    q = dict(request.query_params)
    p = osv_params(q)
    ctx = dict(p=p, columns=osv.COLUMNS, rows=None, totals=None, query=request.url.query, **common(p["database"]))
    if "date_from" in q:
        ds, ctx["rows"], ctx["totals"] = osv_run(p)
        ctx["loaded_at"] = ds.loaded_at
    return templates.TemplateResponse(request, "osv.html", ctx)


@app.get("/osv/export")
def osv_export(request: Request):
    p = osv_params(dict(request.query_params))
    ds, rows, totals = osv_run(p)
    wb = excel.new_workbook()
    ws = wb.active
    ws.title = "ОСВ"
    nxt = excel.add_info(ws, [
        ("ОСВ за период", f"{p['start']:%d.%m.%Y} – {p['end']:%d.%m.%Y}"), ("База", p["database"]),
        ("Объект", p["object_id"]), ("Себестоимость операций",
                                     "пересчитанная (не сохранена)" if p["use_new"] else "из базы (oap_cost)"),
        ("Остатки в сумме", "кол-во x скользящая средняя себестоимость"), ("Сформировано", datetime.now())])
    excel.add_table(ws, osv.COLUMNS, rows, start_row=nxt, totals=totals)
    out = EXPORTS / f"ОСВ_{p['start']:%Y%m%d}_{p['end']:%Y%m%d}{'_recalc' if p['use_new'] else ''}.xlsx"
    wb.save(out)
    return FileResponse(out, filename=out.name,
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# --------------------------------------------------------------------- recalc
@app.get("/recalc", response_class=HTMLResponse)
def recalc_page(request: Request, database: str = "", preview: str = ""):
    pv = recalc.load_preview(preview) if preview else None
    database = check_db(pv.database if pv else database)
    return templates.TemplateResponse(request, "recalc.html", dict(pv=pv, result=None, error=None,
                                                                   **common(database)))


@app.post("/recalc/preview", response_class=HTMLResponse)
def recalc_preview(request: Request, database: str = Form(""), object: int = Form(1), mode: str = Form("all"),
                   date_from: str = Form(""), date_to: str = Form(""), codes: str = Form(""),
                   group: str = Form("")):
    database = check_db(database)
    start = end = None
    if mode == "period":
        start = parse_date(date_from, None)
        end = parse_date(date_to, None)
        if not start or not end or end < start:
            raise HTTPException(400, "period needs a valid date from / date to")
    elif mode != "all":
        raise HTTPException(400, "bad mode")
    pv = recalc.build_preview(database, object, mode, start, end, ops.parse_codes(codes),
                              int(group) if group else None)
    return templates.TemplateResponse(request, "recalc.html", dict(pv=pv, result=None, error=None,
                                                                   **common(database)))


@app.post("/recalc/apply", response_class=HTMLResponse)
def recalc_apply(request: Request, preview_id: str = Form(...), confirm: str = Form("")):
    pv = recalc.load_preview(preview_id)
    result = error = None
    try:
        result = recalc.apply(preview_id, confirm.strip())
        pv = recalc.load_preview(preview_id)
    except Exception as e:  # shown on the page
        error = str(e)
    return templates.TemplateResponse(request, "recalc.html", dict(pv=pv, result=result, error=error,
                                                                   **common(pv.database)))


@app.get("/recalc/download/{pid}")
def recalc_download(pid: str):
    try:
        path = recalc.xlsx_path(pid)
    except ValueError:
        raise HTTPException(404)
    if not path.exists():
        raise HTTPException(404)
    return FileResponse(path, filename=f"пересчет_себестоимости_{pid}.xlsx",
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ------------------------------------------------------------------ inventory
def goods_params(q):
    database = check_db(q.get("database"))
    return dict(database=database, object_id=int(q.get("object") or 1), codes_text=q.get("codes", ""),
                codes=ops.parse_codes(q.get("codes")), group_id=int(q["group"]) if q.get("group") else None,
                include_deleted=q.get("include_deleted") == "1")


def inventory_params(q):
    p = goods_params(q)
    types = {t["prct_id"]: t["prct_name"] for t in inventory.price_types(p["database"])}
    price_type = int_or_none(q.get("price_type")) or inventory.RETAIL
    if price_type not in types:
        raise HTTPException(400, f"unknown price type {price_type}")
    p.update(as_of_date=parse_date(q.get("as_of_date"), date.today()),
             as_of_time=parse_time(q.get("as_of_time"), dt_time(23, 59, 59)),
             stock_filter=choice(q.get("stock_filter"), inventory.STOCK_FILTERS, "nonzero"),
             price_type=price_type, price_types=types, price_name=types[price_type])
    return p


def inventory_run(p):
    ds = ops.get_dataset(p["database"], p["object_id"])
    prices = inventory.load_prices(p["database"], inventory.as_of(p["as_of_date"], p["as_of_time"]),
                                   p["price_type"])
    rows, totals, kpi = inventory.calculate(ds, prices, p["as_of_date"], p["as_of_time"], p["codes"], group_set(p),
                                            p["stock_filter"], p["include_deleted"])
    return ds, rows, totals, kpi


@app.get("/inventory", response_class=HTMLResponse)
def inventory_page(request: Request):
    q = dict(request.query_params)
    p = inventory_params(q)
    ctx = dict(p=p, columns=inventory.columns(p["price_name"], p["price_type"]), filters=inventory.STOCK_FILTERS,
               rows=None, totals=None, kpi=None,
               query=request.url.query, **common(p["database"]))
    if "as_of_date" in q:
        ds, ctx["rows"], ctx["totals"], ctx["kpi"] = inventory_run(p)
        ctx["loaded_at"] = ds.loaded_at
    return templates.TemplateResponse(request, "inventory.html", ctx)


@app.get("/inventory/export")
def inventory_export(request: Request):
    p = inventory_params(dict(request.query_params))
    ds, rows, totals, kpi = inventory_run(p)
    wb = excel.new_workbook()
    ws = wb.active
    ws.title = "Остатки"
    nxt = excel.add_info(ws, [
        ("Остатки на", f"{p['as_of_date']:%d.%m.%Y} {p['as_of_time']:%H:%M:%S}"), ("База", p["database"]),
        ("Объект", p["object_id"]), ("Фильтр остатков", inventory.STOCK_FILTERS[p["stock_filter"]]),
        ("Источник", "проведённые операции до даты и времени (без dir_good_remainders)"),
        ("Себестоимость", "скользящая средняя"),
        ("Тип цены", p["price_name"]), ("Цена", "действовавшая на дату (log_price_changes)"),
        ("Товаров", kpi["count"]), ("Отрицательных остатков", kpi["neg_count"]),
        ("Сформировано", datetime.now())])
    excel.add_table(ws, inventory.columns(p["price_name"], p["price_type"]), rows, start_row=nxt, totals=totals)
    return xlsx_response(wb, f"Остатки_{p['as_of_date']:%Y%m%d}_{p['as_of_time']:%H%M%S}.xlsx")


# ---------------------------------------------------------------------- sales
def sales_params(q):
    p = goods_params(q)
    p["start"], p["end"] = period(q)
    p.update(view=choice(q.get("view"), sales.VIEWS, "item"), use_new=q.get("use_new") == "1",
             customer=int(q["customer"]) if q.get("customer") else None,
             status=int(q["status"]) if q.get("status") else None)
    return p


def sales_run(p):
    ds = ops.get_dataset(p["database"], p["object_id"])
    rows, totals = sales.calculate(ds, p, group_set(p))
    return ds, rows, totals


@app.get("/sales", response_class=HTMLResponse)
def sales_page(request: Request):
    q = dict(request.query_params)
    p = sales_params(q)
    ctx = dict(p=p, views=sales.VIEWS, columns=sales.COLUMNS[p["view"]], rows=None, totals=None,
               customers=sales.customers(p["database"]), statuses=sales.statuses(p["database"]),
               filtered=bool(p["codes"] or p["group_id"] or p["customer"]),
               query=request.url.query, **common(p["database"]))
    if "date_from" in q or "view" in q:
        ds, ctx["rows"], ctx["totals"] = sales_run(p)
        ctx["loaded_at"] = ds.loaded_at
    return templates.TemplateResponse(request, "sales.html", ctx)


@app.get("/sales/export")
def sales_export(request: Request):
    p = sales_params(dict(request.query_params))
    ds, rows, totals = sales_run(p)
    wb = excel.new_workbook()
    ws = wb.active
    ws.title = sales.VIEWS[p["view"]][:31].replace("/", "-")
    info = [("Продажи за период", f"{p['start']:%d.%m.%Y} – {p['end']:%d.%m.%Y}"),
            ("Вид отчёта", sales.VIEWS[p["view"]]), ("База", p["database"]), ("Объект", p["object_id"]),
            ("Себестоимость", "пересчитанная (не сохранена)" if p["use_new"] else "из базы (oap_cost)")]
    if p["customer"]:
        info.append(("Покупатель (id)", p["customer"]))
    if p["status"]:
        info.append(("Статус (id)", p["status"]))
    if p["codes_text"] or p["group_id"]:
        info.append(("Фильтр товаров", f"коды: {p['codes_text'] or '—'}; группа: {p['group_id'] or '—'}"))
    info.append(("Сформировано", datetime.now()))
    nxt = excel.add_info(ws, info)
    excel.add_table(ws, sales.COLUMNS[p["view"]], rows, start_row=nxt, totals=totals)
    return xlsx_response(wb, f"Продажи_{p['view']}_{p['start']:%Y%m%d}_{p['end']:%Y%m%d}"
                             f"{'_recalc' if p['use_new'] else ''}.xlsx")


# ----------------------------------------------------------------- operations
OPS_PAGE = 1000


def int_or_none(s):
    s = (s or "").strip()
    if not s:
        return None
    if not s.isdigit():
        raise HTTPException(400, f"bad number: {s}")
    return int(s)


def operations_params(q):
    p = goods_params(q)
    p["start"], p["end"] = period(q)
    types = [int(t) for t in q.getlist("type") if t.isdigit() and int(t) in ops.TYPE_NAMES]
    p.update(types=types or list(ops.TYPE_NAMES), direction=choice(q.get("direction"), operations.DIRECTIONS, "all"),
             doc=int_or_none(q.get("doc")), customer=int_or_none(q.get("customer")),
             vendor=int_or_none(q.get("vendor")), page=max(int_or_none(q.get("page")) or 1, 1))
    return p


def operations_run(p):
    ds = ops.get_dataset(p["database"], p["object_id"])
    matched, totals, kpi = operations.calculate(ds, p, group_set(p))
    return ds, matched, totals, kpi


@app.get("/operations", response_class=HTMLResponse)
def operations_page(request: Request):
    q = request.query_params
    p = operations_params(q)
    base_query = urlencode([(k, v) for k, v in q.multi_items() if k != "page"])
    ctx = dict(p=p, columns=operations.COLUMNS, type_names=ops.TYPE_NAMES, directions=operations.DIRECTIONS,
               customers=sales.customers(p["database"]), vendors=operations.vendors(p["database"]),
               rows=None, totals=None, kpi=None, query=base_query, **common(p["database"]))
    if "date_from" in q:
        ds, matched, ctx["totals"], ctx["kpi"] = operations_run(p)
        pages = max((len(matched) + OPS_PAGE - 1) // OPS_PAGE, 1)
        page = min(p["page"], pages)
        first = (page - 1) * OPS_PAGE
        ctx.update(rows=operations.rows(ds, matched[first:first + OPS_PAGE]), page=page, pages=pages,
                   first=first + 1, last=min(first + OPS_PAGE, len(matched)), loaded_at=ds.loaded_at)
    return templates.TemplateResponse(request, "operations.html", ctx)


@app.get("/operations/export")
def operations_export(request: Request):
    p = operations_params(request.query_params)
    ds, matched, totals, kpi = operations_run(p)
    wb = excel.new_workbook()
    ws = wb.active
    ws.title = "Операции"
    info = [("Операции за период", f"{p['start']:%d.%m.%Y} – {p['end']:%d.%m.%Y}"), ("База", p["database"]),
            ("Объект", p["object_id"]), ("Типы", ", ".join(ops.TYPE_NAMES[t] for t in sorted(p["types"]))),
            ("Направление", operations.DIRECTIONS[p["direction"]]),
            ("Источник", "проведённые операции (operations), себестоимость из базы (oap_cost)")]
    for key, title in (("doc", "№ документа"), ("customer", "Покупатель (id)"), ("vendor", "Поставщик (id)")):
        if p[key]:
            info.append((title, p[key]))
    if p["codes_text"] or p["group_id"]:
        info.append(("Фильтр товаров", f"коды: {p['codes_text'] or '—'}; группа: {p['group_id'] or '—'}"))
    info += [("Операций", kpi["count"]), ("Сформировано", datetime.now())]
    nxt = excel.add_info(ws, info)
    excel.add_table(ws, operations.COLUMNS, operations.rows(ds, matched), start_row=nxt, totals=totals)
    return xlsx_response(wb, f"Операции_{p['start']:%Y%m%d}_{p['end']:%Y%m%d}.xlsx")


# ------------------------------------------------------------------ financial
def financial_params(q):
    database = check_db(q.get("database"))
    start, end = period(q)
    return dict(database=database, start=start, end=end, object_id=int(q.get("object") or 1),
                include_deleted=q.get("include_deleted") == "1",
                cp_filter=choice(q.get("cp_filter"), financial.CP_FILTERS, "nonzero"))


def financial_run(p):
    ds = ops.get_dataset(p["database"], p["object_id"])
    return ds, financial.calculate(ds, p["start"], p["end"], p["include_deleted"], p["cp_filter"])


@app.get("/financial", response_class=HTMLResponse)
def financial_page(request: Request):
    q = dict(request.query_params)
    p = financial_params(q)
    ctx = dict(p=p, filters=financial.CP_FILTERS, r=None, groups_titles=financial.group_titles(p["start"], p["end"]),
               query=request.url.query, **common(p["database"]))
    if "date_from" in q:
        ds, ctx["r"] = financial_run(p)
        ctx["loaded_at"] = ds.loaded_at
    return templates.TemplateResponse(request, "financial.html", ctx)


def _financial_sheet(ws, info, columns, rows, totals, titles, total_label=None):
    nxt = excel.add_info(ws, info)
    groups = [("", 1, 1), (titles[0], 2, 2), (titles[1], 3, 3), (titles[2], 4, 4)]
    if len(columns) > 4:
        groups.append(("Обороты за период", 5, len(columns)))
    nxt = excel.add_group_header(ws, nxt, groups)
    end = excel.add_table(ws, columns, rows, start_row=nxt, totals=totals)
    if total_label:
        ws.cell(row=end - 2, column=1, value=total_label)
    ws.column_dimensions["A"].width = 50
    for col in "BCDEF":
        ws.column_dimensions[col].width = 22


@app.get("/financial/export")
def financial_export(request: Request):
    p = financial_params(dict(request.query_params))
    ds, r = financial_run(p)
    titles = financial.group_titles(p["start"], p["end"])
    info = [("Финансовый отчёт за период", f"{p['start']:%d.%m.%Y} – {p['end']:%d.%m.%Y}"),
            ("База", p["database"]), ("Объект", p["object_id"]),
            ("Покупатели", "+ покупатель должен нам, − мы должны покупателю"),
            ("Поставщики", "+ поставщик должен нам (предоплата), − мы должны поставщику"),
            ("Сформировано", datetime.now())]
    wb = excel.new_workbook()
    ws = wb.active
    ws.title = "Сводка"
    rows = [dict(x, title=x["title"]) for x in r["summary"]]
    _financial_sheet(ws, info, financial.SUMMARY_COLUMNS, rows, r["total"], titles, r["total"]["title"])
    cp_info = info[:3] + [("Фильтр", financial.CP_FILTERS[p["cp_filter"]])]
    _financial_sheet(wb.create_sheet("Поставщики"), cp_info + [info[4]], financial.VENDOR_COLUMNS, r["vendors"],
                     r["vendors_total"], titles)
    _financial_sheet(wb.create_sheet("Покупатели"), cp_info + [info[3]], financial.CUSTOMER_COLUMNS, r["customers"],
                     r["customers_total"], titles)
    ws = wb.create_sheet("Платежи по типам")
    nxt = excel.add_info(ws, info[:3] + [("Платежи", "проведённые, по pmt_operation_type за период")])
    excel.add_table(ws, financial.PAYMENT_TYPE_COLUMNS, r["payment_types"], start_row=nxt,
                    totals=r["payment_types_total"])
    ws.column_dimensions["C"].width = 38
    return xlsx_response(wb, f"Финансовый_отчёт_{p['start']:%Y%m%d}_{p['end']:%Y%m%d}.xlsx")
