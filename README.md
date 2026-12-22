# EasyTrade reports

Local web reports for an EasyTrade point-of-sale MySQL database
(FastAPI + Jinja2). Reports are read-only; only the cost recalculation page can write, and only
after an explicit confirmation and an automatic backup.

| Page | URL | What it shows |
|---|---|---|
| ОСВ | `/osv` | Turnover balance sheet per product for a period |
| Остатки | `/inventory` | Stock at a given date and time, cost and retail value |
| Продажи | `/sales` | Sales by item, by day, by receipt / customer |
| Операции | `/operations` | Journal of all performed goods operations with filters, paging and Excel export |
| Финансовый отчёт | `/financial` | Cash, bank and customer / vendor balances |
| Пересчёт себестоимости | `/recalc` | Moving average cost recalculation: preview, backup, apply |

Most pages can export to Excel (files are saved in `exports/`).

## Requirements

- Windows, Python 3.10+
- MySQL 5.5+ with the EasyTrade database
- `mysql.exe` and `mysqldump.exe` in `C:\MySQL\bin` (used by backup / restore; path is set in `app/recalc.py`)

## Setup

```powershell
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env      # then edit .env
```

### Database settings (`.env`)

Put the file in the project root. If it is missing, `C:\Program Files (x86)\EasyTrade\.env` is used as
a fallback, and real environment variables override both. See [.env.example](.env.example):

```
EASYTRADE_DB_HOST=127.0.0.1
EASYTRADE_DB_PORT=3306
EASYTRADE_DB_USER=easytrade
EASYTRADE_DB_PASSWORD=change_me
EASYTRADE_DB_NAME=easytrade_db
```

`.env` is git-ignored. Never commit it.

## Run

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

or double-click `run.cmd` (starts on port 8000 and opens the browser). Do not run `python app\main.py`;
the app is a package and must be started through uvicorn.

The first request after a start takes several seconds while operations are loaded into memory.
The data is cached and reloaded automatically when the database changes.

### As a Windows service

From an elevated PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File service\install-service.ps1
powershell -ExecutionPolicy Bypass -File service\install-service.ps1 -BindHost 0.0.0.0 -Port 8001 -OpenFirewall
```

The script creates `venv\`, installs the requirements, registers the `EasyTradeReports` service
(automatic start, restart on failure; default port 8001) and starts it. Logs go to `logs\`.
Remove it with `service\uninstall-service.ps1`.

## Cost recalculation

`/recalc` replays all operations of each product and recalculates `oap_cost` / `oap_cost_cur` and
the stored average (`dir_avg_cost`). Purchases and entries keep their own cost; sales, write-offs,
vendor returns and customer returns are valued at the moving average at that moment.

1. Build a preview (writes nothing) and review the Excel diff.
2. Close the EasyTrade cash registers.
3. Type `APPLY`. A backup of `operations_additional_prop` and `dir_avg_cost` is made first and the
   changes are written in one transaction.

Try it on a copy first: `python tools.py clone-test-db`, then use the `easytrade_db_test` database in the
page.

### Maintenance commands

```powershell
python tools.py backup --database easytrade_db
python tools.py restore backups\<file>.sql.gz --database easytrade_db
python tools.py clone-test-db
```

## Tests

```powershell
python -m pytest tests
```

Tests marked live need a reachable `easytrade_db` and are skipped otherwise. Some of them compare against
fixed figures from one specific database and need adjusting for another one.

## Project layout

```
app/main.py        routes (FastAPI)
app/ops.py         loading operations and reference data (cached dataset)
app/costing.py     moving average cost engine
app/osv.py, inventory.py, sales.py, operations.py, financial.py   reports
app/recalc.py      cost recalculation: preview, backup, apply
app/templates/     HTML templates
tools.py           backup / restore / clone commands
service/           Windows service install scripts
tests/             unit and live tests
```
