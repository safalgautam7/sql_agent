# Current implementation: Days 4–10

## Request flow

```text
localhost browser --signed owner cookie--> app/server.py
CLI --OS owner----------------------------> agent/run_agent.py
  -> per-chat OS lock -> session ownership check
  -> fail-closed input guard -> hashed audit
  -> Gold-only data fingerprint + configuration revision
  -> resume matching SDK session, otherwise start fresh
  -> Claude chooses discovery / sampling / SQL / clarification / report writer
  -> parsed SQL policy -> read-only Snowflake role -> curated physical tables
  -> sanitized rows -> model + safe Steps/messages/Answer -> SSE response
  -> persist successful SDK session; invalidate failed/partial context
```

## Changes by day

| Day | Implementation | Deterministic tests |
|---|---|---|
| 4 | Snowflake connection/routing, schema discovery/sampling, bounded SQL | test_snowflake.py, original test_agent.py |
| 5 | Input classifier fails closed; SQL audit hashes; ask_user choices block further SQL until next turn | test_guards.py |
| 6 | Known private-column rejection and recursive redaction before model/UI output | test_privacy.py |
| 7 | Restricted native writer, completed delegation trace, typed database errors | test_reporting.py |
| 8 | Persistent SQLite index, cross-process chat locks, signed anonymous owner cookie, Gold revision invalidation | test_session.py, test_http.py, answer session tests |
| 9 | Shared run_agent path and CLI adapter | test_entrypoint.py |
| 10 | Snowflake-specific metric/rule docs, reference aggregates, HTTP acceptance suite, demo documentation | acceptance checker and opt-in live tests |

Days 1–3 already existed; their foundation was not rewritten or represented by
artificial empty commits. Earlier history records the SDK/SQL/tool implementation.

## Sessions, freshness and privacy

`.home/agent-state/sessions.sqlite3` indexes SDK IDs by chat and owner. `.home`
also persists SDK transcripts. Do not distribute either. The app accepts the old
`user` JSON property for UI compatibility but establishes browser ownership from
a server-signed HttpOnly cookie. A second browser cannot claim the first one's
chat by changing this property. This is anonymous browser isolation, not login/SSO.

An internal fixed adapter query computes `COUNT(*)` and `HASH_AGG(*)` of accessible
Gold tables for revision detection. That aggregate is never a model-visible metric
or business-answer source. It handles historical updates/deletes that max-date
watermarks miss; hash collision and concurrent changes between fingerprint/query
are residual limitations. Use an explicit publication version/snapshot isolation
for stronger production guarantees. Large warehouses need pipeline-provided
revision IDs rather than scanning every curated table for every question.

OS file locks serialize turns even across local worker processes; a 30-second
wait yields a friendly busy reply. Locks release on cancellation. Different chats
remain independent. Distributed/multi-host deployments require distributed locks
and shared private state. State retention and lock-file cleanup remain operational work.

Known private columns are hidden/rejected. Tool payloads, rows, step output,
captured SDK messages and final answers are redacted before delivery. Regexes do
not detect every name/phone format; combine approved Gold publication, restricted
roles and database masking policies for sensitive production data. User text may
exist in private SDK transcripts and browser history. Logs intentionally avoid raw
exception payloads, SQL literals and questions; policy audit logs contain hashes.

## Metrics and date handling

Snowflake docs use FCT_SALES, SALE_DATE, QUANTITY, UNIT_PRICE and DISCOUNT_AMOUNT.
Computed reporting Net Sales uses `SUM(QUANTITY * UNIT_PRICE - DISCOUNT_AMOUNT)`;
the explicitly requested stored metric uses `SUM(NET_SALES)`. These differ in the
checked warehouse; the distinction is intentional. Relative periods use the day
after `MAX(SALE_DATE)` from Gold, not the machine clock or update timestamp.
Fact/dimension joins use discovered surrogate keys, avoiding duplicate SCD rows.

Mappings are explicit project reporting definitions, not proof of upstream ETL
semantics. Review source contracts before using results as authoritative financial reporting.

## Verification

```bash
.venv/bin/python -m unittest discover -s tests -v
docker compose exec -e RUN_SNOWFLAKE_INTEGRATION=1 app python -m unittest discover -s tests -p test_snowflake_live.py -v
docker compose exec -e RUN_CLAUDE_INTEGRATION=1 app python -m unittest discover -s tests -p test_sdk_live.py -v
docker compose exec app python -m checks.snowflake_acceptance --live
```

The live acceptance checker drives the real `/api/ask` SSE endpoint with cookies,
compares count/date/quantity/net/UPT results against fresh direct Snowflake queries,
and tests refusals, clarification, delegation, memory, chat isolation and ownership.
Its sanitized full evidence is saved under Git-ignored `.home/acceptance.json`.
Tests use credits/warehouse compute only when explicitly opted in. Offline tests
mock external services; they do not silently make paid requests.

SDK-reported costs are recorded per invocation including the separate guard.
They are not a provider-billing reconciliation. Native Agent execution and resume
cost semantics should be checked when upgrading the SDK. Grounding of every word
and numerical claim remains model-guided, not a formal proof or guarantee.
