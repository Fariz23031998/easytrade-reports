# EasyTrade: flaws in average cost and reports

This document describes problems in **EasyTrade itself** (the POS program and the stored
procedures it keeps in `easytrade_db`), not in this `easytrade-reports` project. The project exists
largely to work around them.

Sources:

- The source of the stored procedures and triggers in `easytrade_db` (`SHOW CREATE PROCEDURE`, `SHOW TRIGGERS`).
- Comparison of EasyTrade's exported reports (`ОСВ.xls`, «Движение товаров») with values rebuilt from `operations`.
- Read-only queries against the live database on 22.12.2026.

Each point is marked as **confirmed** (seen in the code and/or the data) or **from code** (follows
from the procedure source but was not reproduced on real data). Section 7 explains how to reproduce
each bug; the average cost and stock-table bugs were reproduced with EasyTrade's own procedures on a
test copy of the database.

## Summary

| Area | Problem | Effect |
|---|---|---|
| Average cost | Stored as one running number, changed only when a purchase is posted or unposted; history is never replayed | Backdated, edited or reordered documents leave wrong costs on later sales |
| Average cost | Negative stock is clamped to 0, and sales made while stock was negative are never re-costed | Cost of sales understated; the reports app's full-history recalculation added **+274.2M** COGS on 76,942 operations |
| Average cost | Unposting a purchase reverses the blend algebraically | Average can become **0** or nonsense, and stays wrong after reposting |
| Average cost | Several lines of the same product in one purchase are blended against the same "stock before" | Wrong weights in 1,059 purchase documents |
| Reports | ОСВ opening/closing value and «Движение товаров» stock value are not quantity × moving average | ОСВ 01.12–22.12.2026: opening understated by **160.3M**, closing by **107.2M** |
| Dates | `pur_date1` (posting date) is empty; purchases are dated by creation time | Report dates and the cost sequence can disagree |
| `dir_good_remainders` | Trigger bugs make it drift from `operations` | **Not used by EasyTrade reports**, so report figures are unaffected |

## 1. How EasyTrade calculates the average cost

The procedures `PerformPurchaseDocument` and `count_avr_cost` implement the average:

- `dir_avg_cost` keeps **one value per product and store** (`avgc_value`, `avgc_value_cur`).
- When a purchase is posted, for each line:
  `Q1` = current stock, computed as the sum of all performed `operations` for the product (all dates, not as of the document date);
  `avg = (Q1 × avg + qty × cost) / (Q1 + qty)`.
- When a purchase is **unposted**, the same procedure runs "backwards":
  `avg = (Q1 × avg − qty × cost) / (Q1 − qty)`.
- Sales, write-offs and vendor returns store the `dir_avg_cost` value current at the moment of the
  operation in `operations_additional_prop.oap_cost`. That value is never revised afterwards.
- Customer returns keep the cost stored on the line and are blended into the average like a
  purchase. Replaying history this way reproduces 2,435 of 2,628 `dir_avg_cost` rows (92.7%), against
  2,411 when returns are valued at the current average.

`count_avr_cost` computes stock from `operations`, not from `dir_good_remainders`, so the
`dir_good_remainders` bugs (section 4) do not affect the average either.

## 2. Flaws in the average cost

### 2.1 No replay of history (confirmed in code)

The average is a single number updated incrementally at posting time. Nothing ever recalculates it
from the operations. Consequences:

- **A backdated purchase** (dated earlier than sales already entered) is blended with the stock as
  of *now*, not as of its date. Sales between its date and the posting moment keep their old cost.
  In this database that is rare: 3 purchases since 01.10.2026 were posted after operations with a later date.
- **Editing a posted line.** `edit_operation` / `edit_mvt_operation` change quantity, product and
  cost directly in `operations` / `operations_additional_prop`. They don't call `count_avr_cost`, and
  nothing re-costs later sales. If the client program doesn't unpost and repost around an edit, the
  average keeps the old figures.
- **Deleting / un-performing** a purchase whose stock has already been partly sold: see 2.3.

### 2.2 Negative stock (confirmed in code and data)

`count_avr_cost` clamps negative stock to zero (`SET Q1 = IF(Q1<0,0,Q1)`), so a purchase that arrives
while stock is negative simply sets the average to the purchase cost. That part is reasonable.

The flaw is that the sales which took the stock below zero were costed at the *old* average, or at
0 when there was none, and are **never corrected** when the goods actually arrive. The cost of those
sales comes from goods that were not yet in stock.

- 483 sales and 13 customer returns have `oap_cost = 0`.
- The full-history recalculation in this project re-costs those quantities at the cost of the
  purchase that covered them. It changed **76,942** stored operation costs and **189** `dir_avg_cost`
  rows, and raised lifetime cost of sales from 246,684.5M to 246,958.7M (**+274.2M**). See
  `logs/recalc_20261222_211508_28dd46.log`. This recalculation has already been applied to the live
  database, so `oap_cost` no longer shows EasyTrade's original values.

### 2.3 Unposting reverses the formula (confirmed in code and on a test copy)

When a posted purchase is unposted, `PerformPurchaseDocument` calls `count_avr_cost` **before** it
flips `opr_performed`, so `Q1` still includes the purchase being removed. Then:

- If the purchase is the whole current stock (`Q1 = qty`), the division is by zero. MySQL returns
  NULL, `IFNULL(..., 0)` turns that into 0, and **the average becomes 0**. Every later sale is then
  costed at 0 until the next purchase.
- If part of the purchase has been sold (`Q1 < qty`), the denominator is negative and the result is
  meaningless. It can be negative or many times the real cost.
- Even when `Q1 > qty`, the "un-blend" restores the previous average exactly only if nothing was sold
  between posting and unposting.

Re-posting the same document blends it again on top of this wrong average. In the test
(section 7, scenario 1), the average went 150 → 0 after unposting, and then to 200 after reposting
the unchanged document. The correct value is 150 throughout.

### 2.4 Same product on several lines of one purchase (confirmed in code and data)

`PerformPurchaseDocument` loops over the lines and calls `count_avr_cost` for each one, but it marks
the operations as performed only **after** the loop. So for a second line of the same product, `Q1`
still excludes the first line's quantity while `avg` already includes its cost. The first line's
quantity is left out of the weights.

In this database 1,059 performed purchase documents contain 1,297 such product repeats, and 989 of
those repeats have lines with different costs. Those are exactly the cases where the weighting error
changes the result.

### 2.5 Smaller issues

- **Rounding.** `count_avr_cost` rounds the stored average to 5 decimals, and some stored averages
  differ in the last digits from an exact replay (for example 19539.685 vs 19539.68509). The effect
  is negligible, but exact comparisons with EasyTrade need a tolerance.
- **No validation of entered values.** EasyTrade accepts purchase lines at zero cost, costs far
  above the sale price, quantities equal to the price, and box-versus-piece mix-ups. These feed
  straight into the average. The reports `exports/Подозрительная_себестоимость_*.xlsx` and
  `exports/Подозрительное_количество_*.xlsx` list them. One example is purchase #161: 10,520 units of
  «Бухоро 1л 8шт» at a per-bottle price, which understated stock value by about 1.06 billion.

## 3. Flaws in EasyTrade's reports

EasyTrade's reports take stock **quantities** from `operations`, not from `dir_good_remainders`. The
quantity and flow columns are correct: rebuilt from `operations` for 01.12–22.12.2026, all 2,332
products matched with 0 differences. The flaws are in the **value** columns.

### 3.1 «Движение товаров»: stock valued at an all-time purchase average (confirmed)

The «Остатка (Утром/Вечером)» stock sums are quantity × **the simple average of every purchase of
the product since 2022**, not the moving average from `dir_avg_cost`.

Example, «ЖИР САНЯ ТАМИН 20 КГ» (12062) on 14.12.2026: the correct average is 562,600, but the report
values stock at about 426,400. The low prices of old purchases pull the all-time average down. The
report's evening stock sum is 13,230,998 against a correct 15,125,072.

When purchase prices change over time, which is true for most products, this method is wrong in both
directions. The «Все расхождения» comparison found 258 affected products on one day.

### 3.2 ОСВ: opening and closing values (confirmed)

For 01.12–22.12.2026:

| | EasyTrade ОСВ | Correct (quantity × moving average) |
|---|---|---|
| Opening value 01.12 | 2,943,283,253 | 3,103,574,616 |
| Closing value 22.12 | 2,858,825,238 | 2,966,035,070 |

- **The report contradicts itself.** The closing quantity equals current stock, yet the closing
  value (2,858.8M) differs from the report's own «Сумма себестоим.» column for the same stock
  (2,965.4M).
- **The method isn't consistent.** 1,126 products have a wrong opening value and 1,123 a wrong
  closing value. Of those, 592 match the all-time purchase average from 3.1, some match the current
  average, and 525 match neither.
- **The value roll-forward doesn't balance.** Opening + purchases − cost of sales ≠ closing, off by
  53.3M across 740 products. Starting from the correct opening value, it balances to within 0.24M.
- **Effect.** Cost of sales derived the accounting way (opening + purchases − closing) comes out at
  3,511.5M, against 3,564.8M in the report's own cost-of-sales column.
- Deleted products (`gd_deleted = 1`) that still have stock are left out of the ОСВ. In this period,
  7 such products with stock worth 3,333,835 were missing from the report.

The cost-of-sales column itself is the sum of the stored `oap_cost`, so it inherits the flaws from section 2.

## 4. `dir_good_remainders` (stock table)

EasyTrade does **not** use this table in its reports, and `count_avr_cost` doesn't use it either.
Both compute stock from `operations`. The table is still maintained by triggers and is unreliable:

- **`operations_AFTER_INSERT`.** For an outgoing operation on a product that has no row yet, it inserts
  `+qty` instead of `−qty`, because the `VALUES` clause uses `NEW.opr_quantity` without the minus sign.
- **`operations_AFTER_UPDATE`.** It reacts only to `opr_performed` changing. Edits to `opr_quantity`,
  `opr_good` or `opr_object` on a performed operation, which is exactly what `edit_operation` does,
  never reach the table.
- **`fn_calc_objects_balance()`** rebuilds the table from scratch, but nothing calls it automatically.

On 22.12.2026, **116 products** had a `dir_good_remainders` quantity different from the sum of
their performed operations. Report figures are unaffected. The table should still not be trusted
for anything else, such as stock shown in lookups or external scripts, without first running
`SELECT fn_calc_objects_balance();`.

## 5. Dates

- `doc_purchases.pur_date1` (posting date) is `0000-00-00` on 33,319 of 33,377 posted purchases.
  When posted, `PerformPurchaseDocument` overwrites `opr_date` / `opr_time` with the document's
  **creation** time (`pur_date0`).
- As a result, a purchase created on one day and posted later appears in date-based reports on
  the creation day, while its effect on the average happened at posting. Sales between the two
  dates are reported after the purchase but were costed without it.
- The real posting moment is not stored anywhere. Only the operation order (`opr_id`) reflects it,
  so this project replays operations in `opr_id` order.

## 6. What to use instead

- **Stock value:** quantity × moving average replayed from `operations`. Use the ОСВ, «Остатки» or
  financial report of this project, not EasyTrade's value columns.
- **Cost of sales:** stored `oap_cost` after a full recalculation on the «Пересчёт себестоимости»
  page. The recalculation re-costs sales made at negative stock and values customer returns at the
  current average.
- **Current stock:** sum of performed `operations`, not `dir_good_remainders`.
- **After unposting, editing or backdating a purchase in EasyTrade:** run a recalculation preview
  for the affected products and check that the average isn't 0 or negative.
- **Before relying on averages:** review the suspicious cost and quantity exports and fix the
  source documents in EasyTrade first. The engine can only replay what was entered.

## 7. How to reproduce

Never reproduce these bugs on the live `easytrade_db`. Each scenario permanently changes the
product's average cost, and some change its stock.

### 7.1 Automatically, with EasyTrade's own procedures (no EasyTrade client needed)

`tests/repro_easytrade_bugs.py` drives EasyTrade's stored procedures (`create_operation`,
`PerformPurchaseDocument`, `count_avr_cost`, `edit_operation`) and triggers the same way the
client does. It runs against a test copy of the database:

```powershell
cd C:\projects\easytrade-reports
venv\Scripts\python.exe tools.py clone-test-db           # full copy -> easytrade_db_test (about 1 minute)
venv\Scripts\python.exe tests\repro_easytrade_bugs.py    # refuses to run on easytrade_db
```

The clone contains the triggers but not the stored procedures, because `mysqldump` skips them by
default. The script copies the four procedures from `easytrade_db` into the test database the first
time it runs; this only reads `easytrade_db`. Each scenario uses a product with no operations and
runs in its own transaction, which is rolled back, so the test database ends up unchanged.

Sales are simulated the way EasyTrade stores them: the current `dir_avg_cost` value becomes the
sale's `oap_cost`. The script assumes the client posts and unposts purchases through
`PerformPurchaseDocument`, which is the only procedure in the database that does.

Output on 22.12.2026:

| # | Scenario | EasyTrade result | Correct |
|---|---|---|---|
| 1 | Purchases 10@100 and 10@200, sell 10, unpost the 10@200 purchase, sell 1, repost it unchanged | Average 150 → **0** after unposting; the sale is costed at **0**; **200** after reposting | 150 throughout |
| 2 | One purchase with two lines of the same product, 10@100 and 10@200, from zero stock | Average **200** | 150 |
| 3 | Purchase 10@100, sell 15, purchase 10@300 | All 15 sold at 100; average 300 | 5 of the sold units cost 300: cost of sales +1,000 |
| 4 | Purchase 10@100 (01.12), sell 10 (10.12), then enter a purchase 10@300 dated 05.12 | The 10.12 sale stays at 100; remaining stock at 300 | Sale at 200; remaining stock at 200 |
| 5 | Post 10@100, then edit the posted line to 20@50 (`edit_operation`) | Average stays **100**; `dir_good_remainders` stays **10** | Average 50; stock 20 |
| 6 | First operation of a product is a sale of 3 | `dir_good_remainders` = **+3** | −3 |
| 7 | Purchase created 01.12 09:00 and posted on 22.12 | `pur_date1` = 0000-00-00; operation dated 01.12 09:00 | Posting date recorded |

### 7.2 Manually, in the EasyTrade program

Point an EasyTrade installation at `easytrade_db_test`. The connection profiles are stored in
`EasyTrade\bases.csv`, which isn't plain text, so add the profile through EasyTrade's own
database/connection settings. If that isn't possible, use a new, clearly named test product on a
quiet day and mark it deleted afterwards.

To check results, look at the product's average cost (or `SELECT avgc_value FROM dir_avg_cost WHERE
avgc_good = <gd_id>`) and the cost of each sale in the operations journal (`oap_cost`).

The results below are expected from the procedure code and the 7.1 runs. They have not yet been
checked by clicking through the program.

1. **Unpost / repost (2.3).** Create test product T. Post a purchase of 10 at 100 and another of
   10 at 200: the average is 150. Sell 10. Open the second purchase and cancel its posting: the
   average becomes 0. Sell 1: its cost is 0. Post the purchase again without changes: the
   average is 200 instead of 150.
2. **Two lines of one product (2.4).** On a new product, create one purchase with two lines of the
   same product, 10 at 100 and 10 at 200, and post it: the average is 200 instead of 150.
3. **Negative stock (2.2).** On a new product, purchase 10 at 100 and sell 15: all 15 are costed
   at 100. Purchase 10 at 300: the average is 300, but the 5 units sold short keep cost 100.
4. **Backdated purchase (2.1).** On a new product, purchase 10 at 100 dated day 1 and sell 10 on
   day 10. Then create a purchase of 10 at 300 dated day 5 and post it. The day-10 sale keeps cost
   100. By date order it should be 200, and the stock left should be valued at 200, not 300.
5. **Editing a posted line (2.1, 4).** Post a purchase of 10 at 100, then change the posted line to
   20 at 50 if the program allows editing without unposting. The average stays 100. Running
   `SELECT objbl_quantity FROM dir_good_remainders WHERE objbl_good = <gd_id>` shows 10 while the
   operations total 20. If the program unposts and reposts on edit, you get scenario 1 instead.
6. **`dir_good_remainders` sign error (4).** Sell 3 of a new product that has never had any
   operation. `dir_good_remainders` shows +3 while the stock is −3. Run
   `SELECT fn_calc_objects_balance();` to rebuild the table and see −3.
7. **Posting date (5).** Create a purchase today, leave it unposted, and post it on another day.
   `doc_purchases.pur_date1` stays `0000-00-00`, and the operations are dated with the creation
   day.

### 7.3 Report value columns (section 3)

These come from the EasyTrade client's reports, so they can't be scripted against the database.
The expected figures follow the all-time purchase average seen in 3.1. The ОСВ value columns did
not follow that method for every product (3.2), so the ОСВ may show a different wrong value.

1. On a new product, purchase 10 at 100 and sell all 10. Then purchase 10 at 300 (the average is
   now 300 because stock was 0).
2. Run «Движение товаров» for today. The stock sum should show 10 × 200 = **2,000**: 200 is the
   average of all purchases, (10×100 + 10×300) / 20. The correct value is 10 × 300 = **3,000**.
3. Run the ОСВ for a period starting tomorrow. The opening value is expected to differ from 3,000.
   Compare it with the report's «Сумма себестоим.» column for the same stock.

The more different purchase prices the product has had, and the more of the older stock has
already been sold, the bigger the gap. On the real data this explains the 160.3M / 107.2M gaps
in section 3.2.
