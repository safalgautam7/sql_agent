# Retail SQL Agent Architecture

This describes the agent and Claude Agent SDK only; frontend rendering is excluded.

## System flow

```mermaid
flowchart TD
    Q[Manager question] --> A[agent/answer.py: answer]
    D[docs/schema.md + rules.md + metrics.md] --> P[agent/prompts.py: SYSTEM_PROMPT]
    P --> C[ClaudeSDKClient: one session per question]
    A --> C
    C --> N{Does the question need data?}
    N -->|No| R[Plain-English reply or refusal]
    N -->|Yes| T[Local SDK tool: run_sql]
    T --> L{Fewer than 3 SQL attempts?}
    L -->|No| E[Return attempt-limit error]
    E --> C
    L -->|Yes| V[agent/db.py: validate SQL]
    V -->|Rejected| F[Return first-line error and attempts remaining]
    V -->|Accepted| DB[Postgres: read-only transaction]
    DB -->|Database error| F
    F --> C
    C -->|Correct SQL within limits| T
    DB --> J[Fetch at most 100 rows; serialize values]
    J --> C
    J --> S[Capture executed SQL, rows and tool steps]
    C --> R
    R --> O[Final Answer: text, SQL, rows, steps, usage]
    S --> O
```

## Modules

| Module | Responsibility |
|---|---|
| `agent/prompts.py` | Loads warehouse documents at import time, wraps them in XML tags, and defines domain, query and answer rules. |
| `agent/answer.py` | Creates the SDK client, registers the local tool, consumes assistant/result messages, and yields a final `Answer`. |
| `agent/tools.py` | Creates a per-question `run_sql` tool with an isolated attempt counter; captures successful SQL/results and all tool steps. |
| `agent/db.py` | Validates SQL, connects with `DATABASE_URL`, executes a bounded read-only query, and converts rows to JSON-friendly dictionaries. |
| `agent/reply.py` | Retains the Day 2 `SqlReply` model for reference; not used by the Day 3 tool flow. |
| `app/contract.py` | Defines the `Answer`, `Step` and `Usage` data contracts returned by the agent. |

## SDK configuration and session lifecycle

- `tools=[]` removes built-in tools. Only `mcp__warehouse__run_sql` is explicitly allowed.
- `create_sdk_mcp_server` hosts the tool **in this Python process**. This is the SDK's local tool mechanism, not a separately deployed MCP service.
- `ClaudeSDKClient` supplies the bidirectional connection needed for local tool calls and results.
- Each question gets a new client and tool counter. Tool results and corrected queries remain in the same SDK session automatically; no manual two-pass loop or `resume` call is needed.
- Cross-question chat memory/session resumption is not implemented.
- `output_format=None`: SQL travels in tool arguments; the final assistant response is plain text.
- `setting_sources=[]` and `strict_mcp_config=True` prevent loading local settings or unrelated MCP servers.
- `permission_mode="dontAsk"` denies tools that have not been explicitly allowed.

## Query execution and limits

1. The tool permits at most **three total execution attempts**, including the initial attempt. Validation failures also consume an attempt.
2. SQLGlot parses PostgreSQL SQL. Validation permits a single SELECT (including read-only CTEs and set operations), documented schema-qualified relations, and an allowlist of reporting functions. It rejects writes, SELECT INTO, row locks, personal customer columns and customer wildcard projections.
3. `DATABASE_URL` must identify a least-privilege read-only role. Every connection also starts a read-only transaction; validation is an additional guard, not a substitute for database permissions.
4. Connection timeout is 5 seconds, statement timeout is 10 seconds, and lock timeout is 2 seconds. A server-side cursor fetches at most 100 rows. Aggregation must happen in SQL; the row cap does not limit all database computation.
5. Decimal values become floats; dates, times and timestamps become ISO strings. Results at the row cap are marked as possibly truncated.
6. PostgreSQL and validation errors are returned to Claude with only their first line and the remaining attempt count. Claude decides how to fix the query.
7. The SDK has an eight-turn limit and a USD 0.50 budget per question. These bound orchestration even if Claude keeps calling after the SQL attempt limit.

## Answer grounding and observability

Claude is instructed to answer in one to three sentences using only returned numeric results, state the period, format money in Rs, and display percentages to one decimal place. SQL percentage columns use a `_pct` suffix and values out of 100.

The latest successful business-data query and its rows are stored together in `Answer.sql` and `Answer.rows`. Supporting queries that only read `etl.load_runs` (including through CTEs), or reference no physical tables, cannot overwrite an existing business-data result. Until a business-data query succeeds, the latest successful supporting query is displayed instead. Mixed business/metadata queries count as business-data queries. Classification uses the parsed SQL, not model-provided labels. Every invocation and its returned data remain available in `Answer.steps` and are returned to Claude regardless of display selection. Final SDK token/cost usage is stored in `Answer.usage`. If all executed queries fail, the application returns a deterministic failure message rather than an unsupported numerical answer.

Answer grounding and semantic correctness remain prompt-driven: this implementation does not independently verify every sentence against the rows. Float conversion can also lose decimal precision; use decimal strings if exact monetary serialization becomes necessary.

## Future external MCP migration

Keep `agent/db.py` as the database adapter. Move the tool wrapper into a separately hosted MCP server and replace the in-process server configuration with that server's transport. Preserve server-side query validation, attempt/rate controls, least-privilege credentials, timeouts and row limits. Remote tool-result capture will need SDK tool-message handling rather than the current shared `Answer` object.

## Tests

```bash
.venv/bin/python -m unittest discover -s tests -v
```

`tests/test_agent.py` covers SQL guards, serialization, bounded execution configuration, tool error recovery, attempt isolation and SDK response formatting without spending API credits. `tests/test_db_live.py` contains opt-in integration checks against the seeded warehouse; run them with `RUN_DB_INTEGRATION=1` and `DATABASE_URL` set to that warehouse's read-only connection URL. These checks exercise the tool-to-Postgres path without Claude authentication. Live chat checks additionally exercise the SDK-to-tool path when credentials are valid.

### Verification in this implementation session

- Automated tests pass, including successful data capture and deterministic failure after exhausted attempts.
- Actual local Postgres/tool checks passed: database error followed by corrected SQL, July 2026 web net sales of Rs 15,393,938.80, a 100-row cap, ISO date conversion, and statement-timeout cancellation.
- After credentials were refreshed, live localhost Claude-driven checks passed for July web sales, relative-month sales, department rankings, October regional sales, schema replies and unsupported requests. Follow-up load metadata originally overwrote business results in the panels; result selection now preserves the business query and rows while retaining supporting queries in the steps.
