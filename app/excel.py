"""xlsx export helpers (styling as in avg_cost.py)."""

from datetime import date, datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

HDR_FILL = PatternFill("solid", fgColor="1F4E78")
HDR_FONT = Font(bold=True, color="FFFFFF")
TOTAL_FILL = PatternFill("solid", fgColor="DDEBF7")
THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)
FMT = {"q": "#,##0.000", "m": "#,##0.00", "t": "@", "d": "yyyy-mm-dd", "i": "0"}


def add_table(ws, columns, rows, start_row=1, totals=None):
    """columns: [(key, title, kind)], rows: list of dicts. Returns next free row."""
    for c, (_, title, _) in enumerate(columns, 1):
        cell = ws.cell(row=start_row, column=c, value=title)
        cell.fill, cell.font, cell.border = HDR_FILL, HDR_FONT, BORDER
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[start_row].height = 45
    r = start_row
    for row in rows:
        r += 1
        for c, (key, _, kind) in enumerate(columns, 1):
            v = row.get(key)
            cell = ws.cell(row=r, column=c, value=v)
            cell.border = BORDER
            if kind in FMT and kind != "t":
                cell.number_format = FMT[kind]
    if totals is not None:
        r += 1
        for c, (key, _, kind) in enumerate(columns, 1):
            v = totals.get(key) if c > 1 else "ИТОГО"
            cell = ws.cell(row=r, column=c, value=v)
            cell.fill, cell.font, cell.border = TOTAL_FILL, Font(bold=True), BORDER
            if kind in FMT and kind != "t":
                cell.number_format = FMT[kind]
    ws.freeze_panes = ws.cell(row=start_row + 1, column=3)
    ws.auto_filter.ref = f"A{start_row}:{get_column_letter(len(columns))}{max(r, start_row + 1)}"
    for c, (key, title, kind) in enumerate(columns, 1):
        width = 45 if key == "name" else (12 if kind in ("t", "i", "d") else 16)
        ws.column_dimensions[get_column_letter(c)].width = width
    return r + 2


def add_group_header(ws, row, groups):
    """groups: [(title, first_col, last_col)] merged above the table header row."""
    for title, c1, c2 in groups:
        if c2 > c1:
            ws.merge_cells(start_row=row, start_column=c1, end_row=row, end_column=c2)
        for c in range(c1, c2 + 1):
            cell = ws.cell(row=row, column=c)
            cell.fill, cell.font, cell.border = HDR_FILL, HDR_FONT, BORDER
        cell = ws.cell(row=row, column=c1, value=title)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[row].height = 30
    return row + 1


def add_info(ws, items, start_row=1):
    for i, (k, v) in enumerate(items):
        ws.cell(row=start_row + i, column=1, value=k).font = Font(bold=True)
        cell = ws.cell(row=start_row + i, column=2, value=v)
        if isinstance(v, (date, datetime)):
            cell.number_format = "yyyy-mm-dd" if type(v) is date else "yyyy-mm-dd hh:mm:ss"
    return start_row + len(items) + 1


def new_workbook():
    return Workbook()
