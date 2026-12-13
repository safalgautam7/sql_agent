# Snowflake retail measures

These are this project's explicit reporting definitions, mapped from the bootcamp
concepts. Discover actual columns before querying. Do not apply PostgreSQL names.

- Sales rows: `COUNT(*)` of the sales fact; this is not transaction count.
- Units: `SUM(QUANTITY)`, including negative returns.
- Gross Sales: `SUM(QUANTITY * UNIT_PRICE)`; UNIT_PRICE is treated as per-unit price
  and DISCOUNT_AMOUNT as the line discount under this project's reporting contract.
- Discount: `SUM(DISCOUNT_AMOUNT)`.
- Net Sales: `SUM(QUANTITY * UNIT_PRICE - DISCOUNT_AMOUNT)`, computed in SQL.
- Stored net-sales total: `SUM(NET_SALES)`, only when explicitly requested as the
  stored field. It differs slightly from the computed reporting measure in the
  checked data; do not silently substitute it for Net Sales.
- Transaction count: `COUNT(DISTINCT TRANSACTION_ID)` under the source's transaction
  identifier contract. If the user needs store-scoped transactions, explicitly
  group by STORE_ID and TRANSACTION_ID before counting; do not concatenate keys.
- ABV: computed Net Sales / transaction count.
- UPT: Units / transaction count.
- ASP: computed Net Sales / Units.
- Discount %: `100.0 * Discount / NULLIF(Gross Sales, 0)`.
- Active locations: count distinct STORE_ID whose computed net-sales total is not zero.
- Sales per location: computed Net Sales / active locations.
- Contribution %: group computed Net Sales / total computed Net Sales * 100.
- Running total: cumulative sum from the start of the requested quarter.

Use NULLIF on denominators. NULL means unavailable/undefined, not necessarily zero.
For money, retain SQL decimal arithmetic; round only the final display calculation.
Currency is formatted as Rs for this project; do not infer currency conversion.

Prior-year comparable days use the date dimension's ISO_WEEK_YEAR minus one,
same ISO_WEEK_NUMBER and ISO_DAY_OF_WEEK, not an assumed 365-day shift.
Like-for-like periods compare only the elapsed comparable trading days.
YoY % is 100 * (current - comparable prior) / NULLIF(comparable prior, 0).

Item bands use computed Net Sales in the requested filter context: sort positive
items descending, classify cumulative contribution into A (first 80%), B (next
15%), C (remaining positive), and D (zero/negative). State the threshold convention
for an item crossing a boundary; do not pretend ambiguous ranking ties are unique.

There is no approved cost or margin measure. Do not calculate profit. Inventory
measures need discovered columns and grain; do not SUM a daily snapshot across
dates and call it current inventory. Do not invent a missing customer dimension.

Before production use, reconcile these mappings with the upstream ETL/data owner.
Schema discovery and plausible SQL cannot independently prove source semantics.
