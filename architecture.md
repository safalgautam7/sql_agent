# Retail SQL Agent Architecture

> Historical Day 4 design. The current Days 5–10 architecture (guards, privacy,
> reporting, persistent owned sessions and Snowflake semantics) is documented in
> [docs/IMPLEMENTATION.md](docs/IMPLEMENTATION.md). PostgreSQL-specific details
> below describe the original adapter, not the active Snowflake connection.

Backend and Claude Agent SDK only; frontend rendering is unchanged.

## System flow

```mermaid
flowchart TD
    Q[Manager question] --> A[agent/answer.py]
    D[Business rules and metric definitions] --> P[System prompt]
    P --> C[ClaudeSDKClient: one session per question]
    A --> C
    C --> T{Choose a tool}
    T --> M[describe_table: live Gold schema]
    T --> S[sample_values: up to 20 Gold values]
    T --> R[run_sql: Gold SELECT]
    M --> DB[Read-only bounded database adapter]
    S --> DB
    R --> V[Parse and validate SQL]
    V --> DB
    DB --> G[Physical Gold tables only]
    DB --> E[One-line summary plus rows or error]
    E --> C
    C -->|Inspect, query, or correct SQL| T
    C --> O[Final plain-English Answer]
    DB --> H[Captured tool steps and selected SQL/rows]
    H --> O
    C --> U[SDK messages and usage]
    U --> O
```

## Modules

| Module | Responsibility |
|---|---|
| `agent/prompts.py` | Loads business rules/metrics, not static schema; instructs live discovery, Gold-only access and SQL-based calculations. |
| `agent/answer.py` | Registers all three tools, runs one SDK session, captures emitted messages and final usage, and yields `Answer`. |
| `agent/tools.py` | Defines read-only MCP tools, per-question call/failure controls, summaries and activity capture. |
| `agent/db.py` | Live physical-table discovery, safe sampling, SQL validation, Gold-only execution, timeouts and serialization. |
| `agent/messages.py` | Serializes all SDK-emitted message/block fields without adding duplicate tool steps. |
| `agent/reply.py` | Legacy structured SQL reply model; unused by this tool flow. |
| `app/contract.py` | Existing backend response contract; unchanged. |

## Three in-process MCP tools

- `describe_table()` lists accessible physical Gold tables.
- `describe_table(table="gold.fact_sales")` returns live non-personal column names and PostgreSQL types.
- `sample_values(table="gold.dim_item", column="department")` returns at most 20 distinct non-null values.
- `run_sql(sql="...")` returns at most 100 rows from a single read-only Gold SELECT.

Every output, including errors, starts with a readable one-line summary followed by a JSON payload.
Typed inputs include parameter descriptions; the optional `table` input uses explicit JSON Schema.
All tools advertise read-only, non-destructive, idempotent and closed-world MCP annotations.
The SDK validates input shape; the adapter independently checks identifiers, relations and SQL.

## Strict Gold data boundary

Model-written SQL must reference at least one physical table in `gold`; all physical relations in
the query, including nested queries, CTEs and set operations, must be schema-qualified Gold tables.
Raw, staging, bronze, silver, ingestion, ETL and direct catalog queries are rejected.

A fixed internal metadata query reads PostgreSQL's catalog solely to discover table/column
definitions. It never supplies ingestion records or business metrics. It allows accessible
ordinary/partitioned Gold tables, excludes views/materialized views/foreign tables, and excludes
inheritance trees with non-Gold or foreign descendants. Thus a Gold view over raw data cannot
bypass the data boundary. Physical tables are checked live before every execution.

The database owner remains responsible for publishing curated data in Gold: the application
cannot determine historical data lineage from a table name or inspect how its rows were loaded.

Customer `full_name`, `email` and `phone` columns are hidden from discovery and rejected in SQL
and sampling. Wildcard projections and whole-row references are blocked; `COUNT(*)` is allowed.
Identifier sampling uses psycopg's identifier quoting after live column validation.

Use a least-privilege, read-only database role with access only to approved Gold tables.
The seeded role is granted Gold access, not ETL access; existing external role grants must be
reviewed separately. Do not rerun the destructive seed script to migrate permissions.

## Sessions, limits and multiple queries

- Only the three registered warehouse tools are allowed; built-in file/shell/web tools are disabled.
- Local settings and unrelated MCP servers are not loaded.
- Each question has fresh tools, counters and `ClaudeSDKClient`; cross-question resumption is not implemented.
- The SDK's bidirectional connection routes local tool calls/results automatically.
- Final output is plain text; SQL travels in tool arguments.
- At most **40 tool calls**, **5 SQL failures**, **32 model turns**, and **USD 0.50** per question.
- Successful queries do not consume the SQL failure allowance. Discovery/sampling errors consume
  tool calls but not SQL failures. Parallel calls are serialized to enforce these limits.
- Errors return their first line plus remaining call/failure allowances, so Claude can repair SQL.
- Final calculations across multiple inputs should use CTEs, subqueries or conditional aggregation:
  PostgreSQL computes the consolidated answer rather than Claude doing cross-query arithmetic.

`Answer.sql` and `Answer.rows` retain the latest successful `run_sql` result. Discovery and sampling
never overwrite it. The prompt asks Claude to execute the final consolidated business query last.
Earlier SQL/results remain in tool steps and SDK messages; results are not automatically merged.

Schema-only responses are allowed after discovery. If SQL was attempted but no query succeeded,
a deterministic failure replaces any unsupported final prose. Grounding of each sentence, completeness
after partial failures and correct business semantics remain prompt-driven, not formally verified.

## Relative dates and execution bounds

Relative periods are anchored to the maximum transaction date in `gold.fact_sales` joined to
`gold.dim_date`; "today" is the following day. This is explicitly the latest Gold transaction
date, not a load timestamp or the machine clock. Empty Gold sales cannot resolve relative periods.
The agent no longer accesses `etl.load_runs`.

Each connection uses a read-only transaction, 5-second connect timeout, 10-second statement timeout,
2-second lock timeout and `pg_catalog` search path. A server-side cursor fetches at most 100 rows;
this caps returned data, not all database computation. Results at the cap are possibly truncated.
Decimals become floats and date/time values become ISO strings; monetary float precision is a
known serialization tradeoff.

## Observability

The tool wrapper records one `Step` per invocation, including rejected/exhausted calls, summaries,
arguments and outputs. The existing `Step.full_output` is a 4,000-character preview.
`Answer.messages` separately captures all messages emitted by `receive_response()` with full
message/block fields, including tool uses/results where emitted by the SDK. This is the SDK-visible
conversation, not hidden model reasoning. `Answer.usage` records final token/cost information.

## Tests

```bash
uv sync --frozen
.venv/bin/python -m unittest discover -s tests -v
```

- `tests/test_agent.py`: offline SQL guards, live-schema adapter mocks, sampling, annotations/input
  schemas, multiple queries, independent failure/call budgets, concurrency, message capture and SDK options.
- `tests/test_db_live.py`: opt-in real PostgreSQL discovery, sampling, error recovery, row cap and timeout.
  Enable with `RUN_DB_INTEGRATION=1` and a Gold warehouse's read-only `DATABASE_URL`.
- `tests/test_sdk_live.py`: opt-in real Claude + MCP + PostgreSQL recovery. The model deliberately
  submits an invalid initial column, reads the actual database error, inspects live schema and writes
  corrected SQL itself. The test never supplies corrected SQL or mocks the SDK/database.
  Enable with `RUN_CLAUDE_INTEGRATION=1`, `DATABASE_URL`, and a valid Claude credential. This uses API credits.
