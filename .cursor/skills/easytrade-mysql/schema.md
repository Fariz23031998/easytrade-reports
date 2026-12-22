# EasyTrade schema reference (easytrade_db)

Columns are prefixed per table (`opr_`, `sls_`, `gd_` ...). Flags are `int` 0/1. Money and
quantities are `double(19,5)`. Text is utf8 and mostly Russian/Uzbek. For anything not listed,
run `scripts/query.py --tables` / `--describe TABLE`.

## Operations (stock movements, one row per good per document line)

**operations** (~670k rows): `opr_id` PK, `opr_type`, `opr_good` -> dir_goods.gd_id,
`opr_quantity`, `opr_date` date, `opr_time` time, `opr_object` -> dir_objects.obj_id,
`opr_document` (id in the doc table chosen by `opr_type`), `opr_id_mvt`, `opr_performed`,
`opr_positive` (1 = stock in, 0 = stock out), `opr_last_update`.

`opr_type`: 1 purchase (doc_purchases), 2 sale (doc_sales), 3 write-off, 4 entered,
5 vendor return (doc_returns), 6 customer return (doc_sales), 7 transfer (doc_movements).

**operations_additional_prop**: `oap_operation` -> operations.opr_id (1:1, use LEFT JOIN),
`oap_cost` / `oap_cost_cur` (unit cost, local / currency), `oap_price1` (sale price),
`oap_price2`, `oap_exchange_rate`, `oap_currency_type`, `oap_last_update`.

**operations_analytics**: large auxiliary table, inspect with `--describe` before using.

## Documents

**doc_sales**: `sls_id` PK, `sls_type` (2 sale, 6 return), `sls_object`, `sls_shift` -> doc_shifts,
`sls_customer` -> dir_customers, `sls_datetime`, `sls_status` -> dir_sales_status.sords_id,
`sls_performed`, `sls_deleted`, `sls_deleted_mark`, `sls_note`, `sls_paid`.
A valid sale: `sls_performed = 1 AND sls_deleted = 0 AND sls_deleted_mark = 0`.

**doc_purchases**: `pur_id` PK, `pur_vendor` -> dir_vendors, `pur_object`, `pur_date0` (created),
`pur_date1` (posted), `pur_performed`, `pur_deleted`, `pur_deleted_mark`, `pur_blocked`, `pur_note`.

**doc_returns** (to vendor): `rtn_id`, `rtn_vendor`, `rtn_object`, `rtn_date0`/`rtn_date1`,
`rtn_performed`, `rtn_deleted`, `rtn_deleted_mark`.

**doc_payments**: `pmt_id`, `pmt_value`, `pmt_exchange_rate`, `pmt_type`, `pmt_operation_type`
(same codes as `opr_type`), `pmt_document`, `pmt_account` -> dir_accounts_2.acct2_id, `pmt_shift`,
`pmt_performed`, `pmt_positive`, `pmt_datetime0`, `pmt_note`.

**doc_cash_operations**: `cop_id`, `cop_type`, `cop_cash`, `cop_shift`, `cop_user`, `cop_payment`,
`cop_value`, `cop_datetime`, `cop_performed`, `cop_deleted`.

Other docs: doc_shifts, doc_movements (`mvt_object1` -> `mvt_object2`), doc_inout (`int_note`),
doc_inventory, doc_revaluation.

## Directories

- **dir_goods**: `gd_id` PK, `gd_code` (the code users type), `gd_name`, `gd_fullname`,
  `gd_articul`, `gd_group` -> dir_groups, `gd_unit` -> dir_units.unt_id, `gd_cost`,
  `gd_deleted`, `gd_deleted_mark`. Users refer to goods by `gd_code`, not `gd_id`.
- **dir_groups**: `grp_id`, `grp_parent_id` (tree), `grp_name`, `grp_depth`.
- **dir_objects** (stores/warehouses): `obj_id`, `obj_name`, `obj_price_type`.
- **dir_avg_cost**: `avgc_good`, `avgc_object`, `avgc_value`, `avgc_value_cur` (current average cost).
- **dir_good_remainders**: PK (`objbl_good`, `objbl_object`), `objbl_quantity` (current stock).
- **dir_prices**: `prc_type`, `prc_good`, `prc_value`, `prc_value_cur`, `prc_deleted`
  (`prc_type = 1` is the retail price).
- **dir_customers**: `cstm_id`, `cstm_name`, `cstm_phone`, `cstm_deleted`.
- **dir_vendors**: `ven_id`, `ven_company_name`, `ven_deleted`.
- **dir_sales_status**: `sords_id`, `sords_name`.
- **log_price_changes**: `lpc_item`, `lpc_price_old`, ... (price history).

## Typical joins

```sql
-- sold lines with cost and price
SELECT s.sls_id, s.sls_datetime, g.gd_code, g.gd_name, o.opr_quantity, p.oap_cost, p.oap_price1
FROM doc_sales s
JOIN operations o ON o.opr_document = s.sls_id AND o.opr_type IN (2, 6) AND o.opr_performed = 1
LEFT JOIN operations_additional_prop p ON p.oap_operation = o.opr_id
JOIN dir_goods g ON g.gd_id = o.opr_good
WHERE s.sls_performed = 1 AND s.sls_deleted = 0 AND s.sls_deleted_mark = 0
  AND s.sls_datetime >= '2026-12-01' AND s.sls_datetime < '2027-01-01';

-- valid purchases only (deleted purchase documents still have operations)
SELECT o.* FROM operations o
JOIN doc_purchases d ON d.pur_id = o.opr_document
WHERE o.opr_type = 1 AND o.opr_performed = 1 AND d.pur_deleted = 0 AND d.pur_deleted_mark = 0;

-- payments of sales
SELECT pm.* FROM doc_payments pm JOIN doc_sales s ON s.sls_id = pm.pmt_document
WHERE pm.pmt_operation_type IN (2, 6) AND pm.pmt_performed = 1;
```
