# Rules for querying the warehouse

Each rule comes with the reason, so you can tell when it applies.

1. **Use the transaction date.** Trading is reported by the day the sale happened, not the
   ingestion timestamp. For Snowflake, use verified date columns and keys in `TGT.FCT_SALES`,
   `TGT.DIM_DATE`, or an appropriate `MART_SALES` view. Do not assume a join key from its name.
2. **Weeks are ISO weeks.** A week starts on Monday and belongs to the year that holds its Thursday,
   so pair ISO week with ISO year, never calendar year. Quarters and months use calendar
   year. The example uses `iso_week`, `iso_year`, and `year`; verify Snowflake equivalents
   or derive them with Snowflake's ISO-specific date functions.
3. **Pick the right version of an item or location.** First verify whether the actual dimensions
   are versioned and how their keys work. In the seeded PostgreSQL example:
   - Joining on `item_key` / `location_key` gives the version that was true on the day of the sale.
     Use this for "what was sold as Menswear at the time".
   - To group by today's hierarchy (the usual case for a report), join to the current row through the
     business id: `dim_item` on `item_id` with `is_current`, `dim_location` on `location_id` with
     `is_current`.
   - Never join sales to every version of an item: totals by department then count some sales twice.
   For Snowflake, apply the same business intent using verified `DIM_ITEM`, `DIM_LOCN`,
   `DIM_SUBCLASS`, and `DIM_DISTRICT` relationships as needed. Do not copy the example keys
   or current-row flags unless the actual metadata and documentation support them.
4. **Returns are negative lines.** Units and amounts are negative on a return. Sum them in; don't
   filter them out unless the question asks for gross sales before returns.
5. **Compute Net Sales from gross and discount.** Use the verified equivalents of gross minus
   discount, summed over the requested period. The seeded PostgreSQL data has inconsistent
   `net_sales_amount` rows; that is not a verified claim about Snowflake. Do not assume a
   Snowflake amount column or precomputed view metric implements this formula without evidence.
6. **Anchor relative periods to warehouse data.** Prefer a documented reporting cutoff from
   a successful load. The seeded PostgreSQL example uses `etl.load_runs`; its existence is
   not established in Snowflake. If no cutoff is documented, use the latest transaction date
   as the last available reporting day and disclose the fallback. Define reporting "today"
   as the following day. "Last month" is the full calendar month before the month containing
   that reporting today. Return period boundaries or labels with the query results.
7. **Personal data stays out of answers.** Don't list customers' names, emails or phones; answer with
   totals, or with customer ids if a list is truly needed.
8. **Do not combine reporting layers as separate sales.** `MART_SALES` views derive from `TGT`.
   Choose an appropriate source; do not union or add their sales totals together. Verify
   join cardinality and view grain to prevent double counting.
