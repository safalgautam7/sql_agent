# Snowflake retail warehouse

## Connection and reporting layers

- Database: `RETAIL_DWH`.
- Warehouse: `COMPUTE_WH`.
- Application role: `READ_ONLY_ROLE`.
- `TGT` is the Gold layer: modeled fact and dimension tables.
- `MART_SALES` contains reporting views derived from the `TGT` tables. It is not
  a separate source of sales to add to the facts.
- `STG` contains raw staging tables with `RAW_PAYLOAD` VARIANT values and load
  metadata. A DAG reading staging data does not make staging the reporting layer.
- `TMP` contains intermediate tables. `CONTROL` and `DQ` support pipeline control
  and data quality, not a documented sales reporting model.

## Confirmed object names

These names were supplied by the warehouse owner. Their columns, keys, grain,
and join relationships have not yet been verified.

### TGT

- `RETAIL_DWH.TGT.FCT_SALES`
- `RETAIL_DWH.TGT.DIM_DATE`
- `RETAIL_DWH.TGT.DIM_ITEM`
- `RETAIL_DWH.TGT.DIM_LOCN`
- `RETAIL_DWH.TGT.DIM_DISTRICT`
- `RETAIL_DWH.TGT.DIM_SUBCLASS`
- `RETAIL_DWH.TGT.FCT_INVENTORY`
- An additional inventory fact exists, but its full name was truncated in the
  supplied listing. Discover its actual name before using it.

### MART_SALES

View names and definitions have not yet been supplied. Use live discovery for
visible view columns. Prefer a view when its documented grain and calculations
match the question; otherwise use verified `TGT` columns and relationships.
Do not assume a view is equivalent to a business metric from its name alone.

### STG and TMP

Both contain `INVENTORY_SNAPSHOT`, `ITEM_MASTER`, `POS_SALES`, and `STORE_MASTER`.
The observed `STG` tables hold raw JSON payloads. JSON field names and types are
not documented; do not invent paths into `RAW_PAYLOAD`.

## Live metadata and remaining documentation

The agent discovers visible columns and column comments in the configured
`SNOWFLAKE_DISCOVERY_SCHEMAS`, normally `TGT,MART_SALES`. This metadata is the
authority for queryable identifiers; this file is architectural context.
Visibility alone does not prove a key, relationship, or metric definition.

Before relying on ambiguous fields, document:

- Sales fact grain; sale date and its relationship to `DIM_DATE`.
- Gross amount, discount amount, units, and transaction identifier.
- Whether any supplied net amount equals the business definition of Net Sales.
- Item/location join keys and uniqueness; where department and region live.
- Versioning/current-row flags, if dimensions use slowly changing versions.
- Reporting-view grain, filters, joins, and precomputed metric definitions.
- Reporting cutoff: an authoritative successful-load date, or a documented
  latest-transaction-date fallback.

Do not assume the old PostgreSQL example (`gold.fact_sales`, `dim_location`,
`etl.load_runs`, etc.) exists in Snowflake. The example is preserved separately
in `schema_postgres.md` for the optional seeded PostgreSQL backend.
