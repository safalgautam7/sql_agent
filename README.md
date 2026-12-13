# Retail warehouse agent

Read-only retail questions, clarification choices, report delegation and persistent
conversations, backed by Snowflake. Open **http://localhost:8501**.

## Snowflake warehouse

Set `WAREHOUSE_BACKEND=snowflake` and `SNOWFLAKE_ACCOUNT`, `SNOWFLAKE_USER`,
`SNOWFLAKE_PASSWORD`, `SNOWFLAKE_ROLE`, `SNOWFLAKE_WAREHOUSE`,
`SNOWFLAKE_DATABASE`, `SNOWFLAKE_SCHEMA` in `.env`. The schema identifies your
curated Gold layer (for this warehouse, `TGT`). Use a read-only role with SELECT
access only to approved tables. Other schemas and views are not exposed.
`SNOWFLAKE_DISCOVERY_SCHEMAS` does not widen this boundary.

Run `docker compose up -d --build --no-deps app` after changing dependencies or
environment settings. Snowflake mode ignores `DATABASE_URL` and does not fall
back to PostgreSQL on errors. The local PostgreSQL service may remain running
but is not used by the Snowflake adapter.

## Start / test

Do not overwrite an existing `.env`. For a new installation, copy `.env.example`
and set either `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`, plus Snowflake settings.

```bash
docker compose up -d --build --no-deps app
docker compose exec app python -m agent.run_agent "Count all sales rows."
.venv/bin/python -m unittest discover -s tests -v

# Real Snowflake checks, no model calls:
docker compose exec -e RUN_SNOWFLAKE_INTEGRATION=1 app python -m unittest discover -s tests -p test_snowflake_live.py -v

# Full HTTP acceptance suite: uses Claude credits and read-only warehouse compute
docker compose exec app python -m checks.snowflake_acceptance --live

# Real model deliberately repairs one invalid column (uses credits)
docker compose exec -e RUN_CLAUDE_INTEGRATION=1 app python -m unittest discover -s tests -p test_sdk_live.py -v
```

`just ask "..."` uses the shared CLI path. `just verify` runs live acceptance.
In Snowflake mode `just check N` runs the full Snowflake acceptance suite, not the
old PostgreSQL day fixtures. PostgreSQL remains available with `WAREHOUSE_BACKEND=postgres`.
Do not run the PostgreSQL seed/customer scripts as Snowflake migrations.

## Features and boundaries

- `agent/run_agent.py`: one guarded entry point for browser and CLI.
- `agent/guards.py`: fail-closed question classifier and hashed decision audit.
- `agent/tools.py`: discovery, sampling, guarded SQL and clickable clarification.
- `agent/privacy.py`: blocks known private columns and redacts tool/UI payloads.
- `agent/reporting.py`: native report-writer agent with no database/file/shell tools.
- `agent/session.py`: SQLite session index, per-chat OS locks, owner checks and
  invalidation when Gold data fingerprints or assistant configuration change.
- `app/identity.py`: signed HttpOnly anonymous browser cookie; submitted `user`
  cannot claim a different browser's chats. CLI uses its OS identity.
- `docs/snowflake_metrics.md` and `docs/snowflake_rules.md`: actual physical mappings
  and explicit reporting definitions, separate from PostgreSQL example documents.

State and SDK transcripts live under `.home/` (Git-ignored). Never publish them.
The data fingerprint is Gold-only `HASH_AGG`, not ETL business evidence. It detects
updates/deletes as well as row additions; it is not cryptographic. Set
`WAREHOUSE_DATA_VERSION` to force reset after an approved publication.

The default per-answer limits are 40 tool calls, 5 SQL failures, 32 model turns,
$0.50 main-agent budget and $0.05 classifier budget. Report costs are SDK-reported,
not reconciled billing statements. No numeric answer is fabricated after total SQL failure.

## Submission / learning

See [DEMO.md](DEMO.md), [current architecture](docs/IMPLEMENTATION.md), and the
[day-by-day learning guide](docs/BOOTCAMP_SNOWFLAKE_LEARNING_GUIDE.md).

This is a local learning/demo service, not a public multi-user deployment. Signed
anonymous cookies are not real authentication. Add SSO/server-derived identity,
rate limits, retention and deployment controls before exposing it publicly.
Regex redaction is defense in depth, not comprehensive PII detection. Metric
mappings must be reconciled with the upstream data owner before production use.
