# Retail agent: bootcamp starter

The app you build over the ten days of the Ycotek bootcamp's AI module: a chat that answers
questions about the retail warehouse in plain English.

You need Docker, [just](https://just.systems/man/en/packages.html) and an Anthropic API key.

```bash
cp .env.example .env     # add your Anthropic API key
just start               # builds the app, loads the warehouse once, serves the chat
```

Then open http://localhost:8501. The first start builds the image and loads the seeded warehouse,
which takes a few minutes; later starts take seconds.

The app runs in Docker with this folder mounted, so your edits reload by themselves. Claude works
inside the container too, so the commands it runs can't reach the rest of your laptop.

```bash
just check 1             # the day's check, with just start running; `all` runs days 3 to 9
just stop                # stop everything; the warehouse keeps its data
just install             # optional: a local environment, so your editor knows the packages
```

## What is already here

- `app/` is the chat UI. Don't edit it. It calls `answer()` and draws whatever fields of the
  returned `Answer` (`app/contract.py`) are filled.
- `agent/answer.py` is where you start. It yields one `Answer` and does nothing else yet.
- `docs/` describes the warehouse for the agent: tables, metric definitions and query rules.
- `db/seed.py` builds a seeded copy of the Gold layer, for days 1–2 and as a fallback later.
- `checks/` holds each day's check questions and the checker behind `just check`.
- `playground/` is a small file with bugs, for day 1. `git checkout playground/` puts it back.

## Your own Gold layer

### Day 3: Snowflake

The agent now generates SQL, runs it, and summarizes up to 100 returned rows.
Database errors are sent back in the same Claude session for up to three repairs.
The UI displays the successful SQL and its rows.

Copy the `SNOWFLAKE_*` settings from `.env.example` into your existing `.env`.
Supply your password privately, or configure a mounted private key file instead.
Use `READ_ONLY_ROLE`, with warehouse/database/schema USAGE and SELECT only on
approved tables/views. Do not connect as SYSADMIN or ACCOUNTADMIN. Secondary roles
are disabled for each connection. SQL prompts are not a database security boundary.

After adding the new dependency and environment variables, rebuild/recreate:

```bash
docker compose up -d --build app
```

Open http://localhost:8501 and try the Day 3 questions. Snowflake column metadata
is loaded from `SNOWFLAKE_DISCOVERY_SCHEMAS` (a comma-separated allowlist, defaulting
to `SNOWFLAKE_SCHEMA`) for each question; the bundled PostgreSQL
schema is not used for Snowflake. The business rules and metric definitions still
apply when the necessary columns exist. Missing metrics should be explained, not
invented. Rotate any exposed credentials before connecting.

For this warehouse, use `SNOWFLAKE_SCHEMA=TGT` and
`SNOWFLAKE_DISCOVERY_SCHEMAS=TGT,MART_SALES`. Grant the read-only role USAGE on
each schema and SELECT on approved reporting tables/views there. `STG` contains
raw VARIANT payloads; seeing its metadata alone does not document the JSON fields.
The presence of a target table does not establish its metric semantics; document
ambiguous amount columns and joins in Snowflake column comments or `docs/`.

Run the isolated tests without warehouse or Claude credentials:

```bash
uv run python -m unittest discover -s tests -v
```

The existing `checks/run.py` reference queries target the seeded PostgreSQL
warehouse, not Snowflake. They are not a Snowflake validation suite.

From day 3 the agent queries the Gold layer you built in Module 2. Set `APP_DATABASE_URL` in `.env`
to a read-only role on it, using `host.docker.internal` for a database on your machine, then
restart. For day 6, `WAREHOUSE_ADMIN_URL=… just customers` adds loyalty customers to it.

Each day's finished result lives on the `day-NN` branch, published after that day's check.
