# Mavuno Import Dashboard — Panel & Query Spec

> **Superseded:** use `docs/mavuno_import_dashboard_tab.md`, which contains everything below plus record lists, exports and the dashboard implementation steps.


Spec for building a detailed operations dashboard for the Mavuno import service
(Pula → intake → Celery workers → Odoo). Every panel below lists its name, the
chart to use, the question it answers, and the exact SQL behind it.

The service already ships a minimal dashboard (`GET /mavuno/status`, backed by
`GET /mavuno/status/summary` → `MavunoDatabase.status_summary()` in
`src/mavuno_import_api/database.py`). This spec is the full version; reuse its
status colours (section 0.5) so both views look consistent.

---

## 0. Ground rules — read before writing any query

### 0.1 Data sources

| Source | Connection setting | What lives there |
|---|---|---|
| Intake DB | `DATABASE_URL` | `mavuno_import_intake`, `mavuno_import_image_actions`, `mavuno_import_skipped_updates`, `mavuno_import_records` |
| Odoo DB | `ODOO_DATABASE_URL` (falls back to `DATABASE_URL`) | `res_partner`, `g2p_reg_id`, `g2p_id_type`, `g2p_land_information`, `g2p_import_source`, … |
| Redis (Celery broker) | `CELERY_BROKER_URL` | Task queue list `mavuno_import`, in-flight hash `unacked` |

In production both DB settings currently point at the same Postgres database
(`socialregistrydb`), which is **also Odoo's live database**. Treat it as
production: the dashboard must never slow it down or lock it.

### 0.2 Safety rules (these caused a real outage — do not skip)

1. **Use a read-only DB role** and open connections in **autocommit** mode.
   Never leave a transaction open: an idle-in-transaction session holding even a
   `SELECT` lock on `mavuno_import_intake` blocks the service's
   `ALTER TABLE … ADD COLUMN IF NOT EXISTS` and freezes all imports.
2. Set on every dashboard connection:
   ```sql
   SET statement_timeout = '30s';
   SET lock_timeout = '2s';
   SET idle_in_transaction_session_timeout = '10s';
   ```
3. **Never select `raw_record`, `raw_payload`, `enriched_payload`,
   `mapped_payload` or `image_payload` in list/aggregate queries.** They are large
   JSONB/base64 blobs; reading them turns a millisecond query into minutes.
   Only the single-record detail view (panel H2) may read `raw_record`, and only
   by primary key.
4. Look up records by `record_id` (indexed), never by JSON fields.
5. Refresh no faster than **60 s** for live panels and **5–15 min** for heavy
   panels (marked 🐢). Cache results server-side; don't let each browser tab
   query the DB.
6. No `UPDATE`/`DELETE`/DDL from the dashboard. Ever.

### 0.3 Recommended indexes (one-time, run by a DBA at a quiet time)

`created_at` and `processed_at` are not indexed, so every date-range panel is a
full scan of a ~2M-row table. Create these **outside a transaction**;
`CONCURRENTLY` avoids blocking imports:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS mavuno_import_intake_created_at_idx
  ON mavuno_import_intake (created_at);
CREATE INDEX CONCURRENTLY IF NOT EXISTS mavuno_import_intake_processed_at_idx
  ON mavuno_import_intake (processed_at);
CREATE INDEX CONCURRENTLY IF NOT EXISTS mavuno_import_image_actions_created_at_idx
  ON mavuno_import_image_actions (created_at);
```

Existing indexes: intake `(record_id)`, `(status)`; image actions `(status)`,
`(partner_id)`, `(record_id)`.

### 0.4 Vocabulary

**Record identity.** `record_id` = `'mavuno-' || <Mavuno farm ID>`, e.g.
`mavuno-ET-e950bafec3b1311a-1` ↔ farm ID `ET-e950bafec3b1311a-1`. Pula resends
records, so one `record_id` can have several intake rows. Count **unique
records** (`count(DISTINCT record_id)`) for business numbers and **rows** for
load/throughput numbers — label which one every panel shows.

**Endpoint** (derived from `write_target`):

| `write_target` | Endpoint label | API route |
|---|---|---|
| `odoo_direct` (or `staging`) | Farmer batch | `POST /mavuno/imports/batch` |
| `odoo_direct_land_information` | Land information | `POST /mavuno/imports/land-information` |

SQL for the label (reuse everywhere):
```sql
CASE WHEN write_target = 'odoo_direct_land_information'
     THEN 'Land information' ELSE 'Farmer batch' END
```

**Intake statuses** (`mavuno_import_intake.status`):

| Status | Meaning | Group |
|---|---|---|
| `received` | Saved, not yet queued (sync mode only) | Pending |
| `queued` | Saved and waiting for a worker | Pending |
| `processing` | A worker is on it now | Pending |
| `retrying` | Hit a transient error (timeout, 5xx…); will retry, max 3 times | Pending |
| `success` | Written to Odoo | Done |
| `skipped` | Farmer already exists and updates are disabled, or the farmer is ODK-sourced | Done |
| `failed` | Permanent failure; see `error` | Failed |

**Image action statuses** (`mavuno_import_image_actions.status`): `queued`,
`success`, `failed` (the code also counts `skipped`). `image_label` is
`land_certificate` (`target_model = 'g2p_land_information'`) or a survey image
label (`target_model = 'res_partner'`).

**Unique-record outcome.** A record's outcome across all its attempts:
`success` if any attempt succeeded → else `skipped` if any was skipped → else
`pending` if any is still received/queued/processing/retrying → else `failed`.

**Days** are bucketed in Ethiopian time: `(ts AT TIME ZONE 'Africa/Addis_Ababa')::date`.

### 0.5 Status colours (match the existing `/mavuno/status` page)

| Status | Colour |
|---|---|
| success / stored | `#2f8f63` |
| failed | `#c95042` |
| queued / received | `#d39a32` |
| processing | `#e0b75c` (lighter amber, so it's distinct from queued) |
| retrying | `#9670c9` |
| skipped | `#82908a` |

### 0.6 Failure categories (reuse this CASE wherever errors are grouped)

Raw error strings embed codes, IDs and URLs, so grouping on them directly gives
thousands of one-row groups. Group by this category, with an "owner" so the
dashboard shows who has to act:

```sql
CASE
  WHEN error ILIKE 'Manually marked failed%' OR error ILIKE 'Superseded%'
       THEN 'Manual cleanup'
  WHEN error ILIKE '%Request has expired%'
    OR (error ILIKE 'Image processing failed during fetch%' AND error ILIKE '%403%')
       THEN 'Expired image link'
  WHEN error ILIKE 'Image processing failed%'
       THEN 'Image processing (other)'
  WHEN error ILIKE 'Location match not found%'
    OR error ILIKE 'Ambiguous location code%'
    OR error ILIKE 'Missing required location value%'
    OR error ILIKE '%does not belong to the farmer''s registered woreda%'
       THEN 'Location / kebele mismatch'
  WHEN error ILIKE 'No matching farmer found%'
       THEN 'Farmer not found'
  WHEN error ILIKE '%matched different partners%'
       THEN 'Conflicting identifiers'
  WHEN error ILIKE 'additional\_farmers[%' OR error ILIKE 'other\_household\_members[%'
    OR error ILIKE '%household%' OR error ILIKE '%membership%'
       THEN 'Household'
  WHEN error ILIKE 'Farmer payload must include%' OR error ILIKE 'Invalid %'
    OR error ILIKE '%must be%' OR error ILIKE '%is required%'
       THEN 'Payload validation'
  WHEN error ~* '(timed out|timeout|connection|temporar|unavailable|gateway)'
       THEN 'Network / transient'
  WHEN error = '''payload'''
       THEN 'System bug (legacy routing)'
  ELSE 'Other'
END
```

In the panel queries below, `<failure_category_case>` stands for this whole
expression. Keep it in one place in the backend, as a SQL fragment or a view,
rather than copying it into each query.

| Category | Owner | Action |
|---|---|---|
| Expired image link | Pula + Ops | Pula resends with fresh S3 links (presigned URLs live 7 days); Ops keeps the queue short |
| Location / kebele mismatch | Pula / data | Fix location codes, or add missing kebeles in Odoo |
| Payload validation, Household, Conflicting identifiers | Pula | Fix the data and resend |
| Farmer not found | Pula | Send the farmer record before the land update |
| Network / transient, System bug, Image processing (other) | Us | Investigate |
| Manual cleanup | Us | Informational (rows we expired by hand) |

Errors-to-normalised-text, for "top reasons" tables (replaces runs of digits and
IDs with `<N>`):
```sql
regexp_replace(left(error, 150), '[0-9A-Za-z/_-]*[0-9]{3,}[0-9A-Za-z/_-]*', '<N>', 'g')
```

### 0.7 Parameters

Panels take `:from` / `:to` (timestamptz; default last 14 days) and an optional
`:endpoint` filter (`'Farmer batch'`, `'Land information'` or all). Parameterise.
Never string-format user input into SQL.

---

## A. Overview — top row KPI tiles

### A1. Records received
- **Chart:** KPI tiles: "Received today", "Received (range)", "Unique records (range)".
- **Answers:** How much is Pula sending?
```sql
SELECT count(*) FILTER (WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'Africa/Addis_Ababa') AT TIME ZONE 'Africa/Addis_Ababa') AS received_today,
       count(*)                  AS received_in_range,
       count(DISTINCT record_id) AS unique_records_in_range
FROM mavuno_import_intake
WHERE created_at >= :from AND created_at < :to;
```
`received_today` is only correct when the selected range includes today. Either
run it as a separate query with no range filter, or pin this tile to the default range.

### A2. Outcome of unique records 🐢
- **Chart:** KPI tiles (Success %, Failed, Pending) plus a 100%-stacked horizontal bar per endpoint.
- **Answers:** Of the records Pula sent in the range, how many made it into Odoo?
```sql
WITH per_record AS (
  SELECT CASE WHEN write_target = 'odoo_direct_land_information'
              THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
         coalesce(record_id, 'intake:' || id) AS rid,
         CASE
           WHEN bool_or(status = 'success') THEN 'success'
           WHEN bool_or(status = 'skipped') THEN 'skipped'
           WHEN bool_or(status IN ('received','queued','processing','retrying')) THEN 'pending'
           ELSE 'failed'
         END AS outcome
  FROM mavuno_import_intake
  WHERE created_at >= :from AND created_at < :to
  GROUP BY 1, 2
)
SELECT coalesce(endpoint, 'Total') AS endpoint,
       count(*) AS unique_records,
       count(*) FILTER (WHERE outcome = 'success') AS success,
       count(*) FILTER (WHERE outcome = 'skipped') AS skipped,
       count(*) FILTER (WHERE outcome = 'pending') AS pending,
       count(*) FILTER (WHERE outcome = 'failed')  AS failed,
       round(100.0 * count(*) FILTER (WHERE outcome = 'success') / nullif(count(*), 0), 1) AS success_pct
FROM per_record
GROUP BY ROLLUP (endpoint)
ORDER BY endpoint NULLS LAST;
```

### A3. Queue backlog and age
- **Chart:** KPI tiles: "Queued now", "Oldest queued (age)", "Stuck in processing".
  Colour "Oldest queued": green < 6 h, amber 6–48 h, **red > 48 h**. Past
  ~5 days, records start failing with "Expired image link".
```sql
SELECT count(*) FILTER (WHERE status = 'queued')                       AS queued,
       now() - min(created_at) FILTER (WHERE status = 'queued')        AS oldest_queued_age,
       count(*) FILTER (WHERE status = 'retrying')                     AS retrying,
       count(*) FILTER (WHERE status = 'processing')                   AS processing,
       count(*) FILTER (WHERE status = 'processing'
                          AND updated_at < now() - interval '10 minutes') AS stuck_processing
FROM mavuno_import_intake
WHERE status IN ('queued', 'retrying', 'processing');
```

### A4. Throughput and time to drain
- **Chart:** KPI tiles: "Processed last hour", "Rate (records/min)", "ETA to empty queue".
- **Answers:** Are the workers keeping up?
```sql
WITH rate AS (
  SELECT count(*) AS last_hour, count(*) / 60.0 AS per_min
  FROM mavuno_import_intake
  WHERE processed_at >= now() - interval '60 minutes'
),
backlog AS (
  SELECT count(*) AS queued FROM mavuno_import_intake WHERE status = 'queued'
)
SELECT rate.last_hour,
       round(rate.per_min, 1) AS per_min,
       backlog.queued,
       CASE WHEN rate.per_min > 0
            THEN make_interval(mins => (backlog.queued / rate.per_min)::int) END AS eta_to_drain
FROM rate, backlog;
```
Show ETA in red when it exceeds 5 days (the image-link lifetime risk).

---

## B. Trends

### B1. Daily intake by status
- **Chart:** Stacked column per day (status colours), one series per status;
  endpoint filter. Overlay line: failed %.
```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       CASE WHEN write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       status,
       count(*) AS rows
FROM mavuno_import_intake
WHERE created_at >= :from AND created_at < :to
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3;
```
Failed % per day = failed / total rows of that day (compute client-side from the same result).

### B2. Daily summary table
- **Chart:** Table, newest day first. This is the table used in Pula meetings.
```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       CASE WHEN write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       count(*)                                               AS rows_received,
       count(DISTINCT record_id)                              AS unique_records,
       count(*) FILTER (WHERE status = 'success')             AS success,
       count(*) FILTER (WHERE status = 'failed')              AS failed,
       count(*) FILTER (WHERE status IN ('received','queued','processing','retrying')) AS pending,
       round(100.0 * count(*) FILTER (WHERE status = 'failed') / count(*), 1) AS failed_pct
FROM mavuno_import_intake
WHERE created_at >= :from AND created_at < :to
GROUP BY 1, 2
ORDER BY 1 DESC, 2;
```

### B3. Processing throughput (10-minute buckets)
- **Chart:** Stacked area, last 24 h: success vs failed per 10 minutes.
- **Answers:** Is processing steady, stalling (gaps), or speeding up after a change?
```sql
SELECT date_trunc('hour', processed_at)
         + floor(extract(minute FROM processed_at) / 10) * interval '10 minutes' AS bucket,
       count(*) FILTER (WHERE status = 'success') AS success,
       count(*) FILTER (WHERE status = 'failed')  AS failed,
       count(*) FILTER (WHERE status = 'skipped') AS skipped
FROM mavuno_import_intake
WHERE processed_at >= now() - interval '24 hours'
GROUP BY 1
ORDER BY 1;
```
A flat-zero stretch means the workers were stalled. Correlate it with panel D4.

### B4. Queue latency (time from received to processed)
- **Chart:** Line per day: median and p90 hours between `created_at` and `processed_at`.
```sql
SELECT (processed_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS processed_day,
       round(extract(epoch FROM percentile_cont(0.5) WITHIN GROUP (ORDER BY processed_at - created_at)) / 3600, 2) AS median_hours,
       round(extract(epoch FROM percentile_cont(0.9) WITHIN GROUP (ORDER BY processed_at - created_at)) / 3600, 2) AS p90_hours
FROM mavuno_import_intake
WHERE processed_at >= :from AND processed_at < :to
GROUP BY 1
ORDER BY 1;
```
Add a red reference line at 120 h (5 days), the safe limit before image links expire.

---

## C. Failures

### C1. Failures by category 🐢
- **Chart:** Donut (category share) plus a table with an Owner column (section 0.6).
- **Answers:** Is it Pula's data or our system?
- Counts **unresolved unique records**: the latest failure per record, excluding records that later succeeded or are pending again.
```sql
WITH latest_failure AS (
  SELECT DISTINCT ON (write_target, record_id) write_target, record_id, error
  FROM mavuno_import_intake
  WHERE status = 'failed' AND record_id IS NOT NULL
    AND created_at >= :from AND created_at < :to
  ORDER BY write_target, record_id, created_at DESC
),
unresolved AS (
  SELECT f.* FROM latest_failure f
  WHERE NOT EXISTS (
    SELECT 1 FROM mavuno_import_intake s
    WHERE s.record_id = f.record_id AND s.write_target = f.write_target
      AND s.status IN ('success','skipped','received','queued','processing','retrying'))
)
SELECT /* failure_category CASE from 0.6 */ <failure_category_case> AS failure_category,
       count(*) AS records
FROM unresolved
GROUP BY 1
ORDER BY records DESC;
```

### C2. Failure categories over time
- **Chart:** Stacked column per day by `failure_category`.
```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       <failure_category_case> AS failure_category,
       count(*) AS rows
FROM mavuno_import_intake
WHERE status = 'failed' AND created_at >= :from AND created_at < :to
GROUP BY 1, 2
ORDER BY 1, 2;
```

### C3. Top failure reasons 🐢
- **Chart:** Table (endpoint, category, normalised reason, records, example record ID,
  example full error), sorted by records. Click-through opens panel H2.
```sql
WITH latest_failure AS (
  SELECT DISTINCT ON (write_target, record_id) write_target, record_id, error
  FROM mavuno_import_intake
  WHERE status = 'failed' AND record_id IS NOT NULL
    AND created_at >= :from AND created_at < :to
  ORDER BY write_target, record_id, created_at DESC
)
SELECT CASE WHEN write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       <failure_category_case> AS failure_category,
       regexp_replace(left(error, 150), '[0-9A-Za-z/_-]*[0-9]{3,}[0-9A-Za-z/_-]*', '<N>', 'g') AS reason,
       count(*)       AS records,
       min(record_id) AS example_record_id,
       min(error)     AS example_full_error
FROM latest_failure
GROUP BY 1, 2, 3
ORDER BY records DESC
LIMIT 50;
```

### C4. Failed records list (export)
- **Chart:** Paginated table with CSV export. Filters: date range, endpoint, category.
- **Use:** The list sent to Pula for resending.
```sql
SELECT id AS intake_id,
       record_id,
       replace(record_id, 'mavuno-', '') AS mavuno_farm_id,
       batch_reference,
       CASE WHEN write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       <failure_category_case> AS failure_category,
       left(error, 300) AS error,
       retry_count,
       created_at AT TIME ZONE 'Africa/Addis_Ababa' AS received_local,
       processed_at AT TIME ZONE 'Africa/Addis_Ababa' AS processed_local
FROM mavuno_import_intake
WHERE status = 'failed' AND created_at >= :from AND created_at < :to
ORDER BY created_at DESC
LIMIT :limit OFFSET :offset;
```

---

## D. Queue & system health (ops view)

### D1. Pending rows by received day
- **Chart:** Column per received day, stacked by pending status. Highlight days older than 5 days in red.
- **Answers:** How old is the backlog, and which days are at risk of expired image links?
```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS received_day,
       status,
       count(*) AS rows,
       count(DISTINCT record_id) AS unique_records
FROM mavuno_import_intake
WHERE status IN ('received', 'queued', 'processing', 'retrying')
GROUP BY 1, 2
ORDER BY 1, 2;
```

### D2. Redis queue vs database queue
- **Chart:** Three KPI tiles: "Redis waiting", "Redis in-flight", "DB queued", plus a
  warning badge when they diverge.
- **Not SQL.** The dashboard backend reads Redis using `CELERY_BROKER_URL`:
  ```python
  r = redis.Redis.from_url(os.environ["CELERY_BROKER_URL"])
  waiting   = r.llen("mavuno_import")   # task_default_queue in celery_app.py
  in_flight = r.hlen("unacked")
  ```
  `DB queued` comes from panel A3.
- **How to read it:**
  - **Redis waiting much greater than DB queued:** stale tasks. The worker processes them anyway because it doesn't check status.
  - **DB queued much greater than Redis waiting:** lost tasks. Those rows will never be processed until they're requeued.

  Show both conditions as amber or red alerts.

### D3. Stuck and overdue rows
- **Chart:** Table (empty = healthy).
```sql
SELECT id AS intake_id, record_id, status, retry_count,
       now() - updated_at AS since_last_update,
       next_retry_at, left(error, 120) AS error
FROM mavuno_import_intake
WHERE (status = 'processing' AND updated_at < now() - interval '10 minutes')
   OR (status = 'retrying'   AND next_retry_at < now() - interval '15 minutes')
ORDER BY updated_at
LIMIT 200;
```

### D4. Database blocking (requires the `pg_monitor` role)
- **Chart:** Table with an alert badge when non-empty. Refresh every 30–60 s.
- **Answers:** Is something holding a lock that freezes the workers or the API? This was the root cause of the October 2026 outage.
```sql
SELECT a.pid,
       a.usename,
       a.client_addr,
       a.state,
       clock_timestamp() - a.xact_start  AS transaction_age,
       clock_timestamp() - a.query_start AS query_age,
       a.wait_event_type,
       pg_blocking_pids(a.pid)           AS blocked_by,
       left(regexp_replace(a.query, '\s+', ' ', 'g'), 120) AS query
FROM pg_stat_activity a
WHERE a.datname = current_database()
  AND a.pid <> pg_backend_pid()
  AND (a.wait_event_type = 'Lock'
       OR (a.state LIKE 'idle in transaction%' AND clock_timestamp() - a.xact_start > interval '1 minute'))
ORDER BY a.xact_start;
```
Use `clock_timestamp()`, not `now()`. `now()` is frozen at the start of the
current transaction and produces misleading negative ages.

### D5. Table health
- **Chart:** Table. Refresh every 15 min.
```sql
SELECT relname,
       n_live_tup,
       n_dead_tup,
       round(100.0 * n_dead_tup / greatest(n_live_tup, 1), 1) AS dead_pct,
       last_autovacuum,
       last_autoanalyze,
       pg_size_pretty(pg_total_relation_size(relid)) AS total_size
FROM pg_stat_user_tables
WHERE relname LIKE 'mavuno_import%'
ORDER BY pg_total_relation_size(relid) DESC;
```
Show `dead_pct` amber above 20% and red above 40%.

### D6. Workers (optional, via Celery)
- **Chart:** Tiles: workers online, concurrency, active tasks with their age.
- The backend calls `celery_app.control.inspect().stats()` and `.active()`
  (from `mavuno_import_api.celery_app`). In each active task, `time_start` is a
  Unix timestamp; flag any task running for more than 2 minutes.

---

## E. Images (land certificates and survey images)

### E1. Image actions by label and status
- **Chart:** Stacked bar per `image_label`, by status.
```sql
SELECT image_label, target_model, status, count(*) AS n
FROM mavuno_import_image_actions
WHERE created_at >= :from AND created_at < :to
GROUP BY 1, 2, 3
ORDER BY 1, 2, 3;
```

### E2. Image success rate per day
- **Chart:** Line: success % per day, with a column of total actions.
```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       count(*) AS actions,
       count(*) FILTER (WHERE status = 'success') AS success,
       count(*) FILTER (WHERE status = 'failed')  AS failed,
       round(100.0 * count(*) FILTER (WHERE status = 'success') / count(*), 1) AS success_pct
FROM mavuno_import_image_actions
WHERE created_at >= :from AND created_at < :to
GROUP BY 1
ORDER BY 1;
```

### E3. Image failure reasons
- **Chart:** Horizontal bar.
- Image-action errors look like `Image processing failed during attach; action_id=…; reason=<text>`, so group on the `reason=` part:
```sql
SELECT regexp_replace(left(coalesce(substring(error FROM 'reason=(.*)$'), error), 120),
                      '[0-9A-Za-z/_-]*[0-9]{3,}[0-9A-Za-z/_-]*', '<N>', 'g') AS reason,
       count(*) AS n
FROM mavuno_import_image_actions
WHERE status = 'failed' AND created_at >= :from AND created_at < :to
GROUP BY 1
ORDER BY n DESC
LIMIT 20;
```

Image *fetch* failures (for example, expired S3 links) fail the whole intake record
before any image action is created. They appear in section C as
"Expired image link", not here. Label the panels so this is clear.

---

## F. Land-information endpoint

Panels A2, B1, B2, C1 and C3 already split by endpoint. Add one dedicated tile:

### F1. Land-information activity
- **Chart:** Tiles: "Last received", "Received (7 d)", "Success % (7 d)". Show
  "Last received" amber if it was more than 3 days ago, because the endpoint may have gone quiet.
```sql
SELECT max(created_at) AT TIME ZONE 'Africa/Addis_Ababa' AS last_received,
       count(*) FILTER (WHERE created_at >= now() - interval '7 days') AS received_7d,
       round(100.0 * count(*) FILTER (WHERE created_at >= now() - interval '7 days' AND status = 'success')
             / nullif(count(*) FILTER (WHERE created_at >= now() - interval '7 days'), 0), 1) AS success_pct_7d
FROM mavuno_import_intake
WHERE write_target = 'odoo_direct_land_information';
```

Land-update outcomes also include `skipped` with reason
"Existing partner matched with ODK import source", and `failed` with
"No matching farmer found by farm_id or national_id."

---

## G. Skipped updates

### G1. Skipped existing partners
- **Chart:** Table by reason, plus a daily column chart.
```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       coalesce(reason, status) AS reason,
       count(*) AS rows,
       count(DISTINCT matched_partner_id) AS partners
FROM mavuno_import_skipped_updates
WHERE created_at >= :from AND created_at < :to
GROUP BY 1, 2
ORDER BY 1 DESC, rows DESC;
```

---

## H. Record lookup (search page)

Input: a list of farm IDs or record IDs (accept both `ET-…` and `mavuno-ET-…`).

### H1. Intake history for the given IDs
- **Chart:** Table, one row per attempt; IDs never seen show a single empty row.
- Index-only lookup on `record_id`. **Do not** add an `OR` on JSON fields, because that forces a full scan.
```sql
WITH ids AS (
  SELECT DISTINCT
         regexp_replace(btrim(v), '^mavuno-', '')             AS mavuno_farm_id,
         'mavuno-' || regexp_replace(btrim(v), '^mavuno-', '') AS record_id
  FROM unnest(:ids::text[]) AS v
)
SELECT ids.mavuno_farm_id,
       i.id AS intake_id, i.record_id, i.batch_reference,
       CASE WHEN i.write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       i.status, i.error, i.retry_count, i.partner_id, i.partner_name,
       i.created_at AT TIME ZONE 'Africa/Addis_Ababa'   AS received_local,
       i.processed_at AT TIME ZONE 'Africa/Addis_Ababa' AS processed_local
FROM ids
LEFT JOIN mavuno_import_intake i ON i.record_id = ids.record_id
ORDER BY ids.mavuno_farm_id, i.created_at DESC;
```

### H2. Single intake row detail
- **Chart:** Detail view with a collapsible JSON viewer. This is the only panel allowed to read payloads.
```sql
SELECT id, record_id, batch_reference, write_target, status, error, retry_count,
       partner_id, partner_name, created_at, updated_at, processed_at,
       raw_record
FROM mavuno_import_intake
WHERE id = :intake_id;
```
`raw_record` can contain presigned S3 URLs. Render them as text and do not
auto-load the images (see the security note in section I).

### H3. Odoo farmer profile for the given IDs (Odoo DB)
```sql
WITH ids AS (
  SELECT DISTINCT regexp_replace(btrim(v), '^mavuno-', '') AS mavuno_farm_id
  FROM unnest(:ids::text[]) AS v
)
SELECT ids.mavuno_farm_id,
       rp.id AS partner_id, rp.name, rp.is_farmer, rp.active,
       src.code AS import_source, rp.create_date,
       CASE WHEN rp.id IS NULL THEN 'Not in Odoo'
            WHEN rp.is_farmer = 'yes' THEN 'Farmer profile found'
            ELSE 'Partner found, not a farmer' END AS result
FROM ids
LEFT JOIN g2p_id_type typ ON typ.name = 'Mavuno Farmer ID'
LEFT JOIN g2p_reg_id reg  ON reg.id_type = typ.id AND reg.value = ids.mavuno_farm_id
LEFT JOIN res_partner rp  ON rp.id = reg.partner_id
LEFT JOIN g2p_import_source src ON src.id = rp.rec_import_source
ORDER BY result, ids.mavuno_farm_id;
```
More than one row for a farm ID means duplicate partners share that ID. Flag it.

---

## I. Odoo outcome (Odoo DB, optional)

### I1. Pula farmers created in Odoo per day
- **Chart:** Column per day.
- **Answers:** Is data actually landing in Odoo? This cross-checks panel B1's success counts.
- Odoo's `create_date` is a UTC timestamp without a time zone.
```sql
SELECT ((rp.create_date AT TIME ZONE 'UTC') AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       count(*) AS farmers_created
FROM res_partner rp
JOIN g2p_import_source src ON src.id = rp.rec_import_source
WHERE lower(src.code) = 'pula'
  AND rp.is_farmer = 'yes'
  AND NOT rp.is_group
  AND rp.create_date >= (:from AT TIME ZONE 'UTC')
GROUP BY 1
ORDER BY 1;
```

### I2. Duplicate identifiers (data-quality alert) 🐢
- **Chart:** KPI tile (count) plus a drill-down table. Refresh daily.
```sql
SELECT typ.name AS id_type, reg.value,
       count(DISTINCT reg.partner_id) AS partners,
       array_agg(DISTINCT reg.partner_id) AS partner_ids
FROM g2p_reg_id reg
JOIN g2p_id_type typ ON typ.id = reg.id_type
WHERE typ.name IN ('Mavuno Farmer ID', 'UID', 'RID', 'FAN')
GROUP BY 1, 2
HAVING count(DISTINCT reg.partner_id) > 1
ORDER BY partners DESC;
```
The importer matches farmers by these IDs and takes the first match, so
duplicates mean updates can land on the wrong partner.

---

## Suggested layout

1. **Header row:** A1, A2, A3, A4 tiles, plus the D2 alert badge and the D4 alert badge.
2. **Trends:** B1 (wide) | B3 (wide); B2 table below; B4.
3. **Failures:** C1 donut | C2 stacked columns; C3 table; C4 export.
4. **Ops:** D1 | D3 | D5 | D6.
5. **Images:** E1 | E2 | E3.
6. **Endpoints and other:** F1 | G1 | I1 | I2.
7. **Search page:** H1 → H2, with H3 alongside.

## Security notes

- Error strings and `raw_record` contain **presigned S3 URLs** for farmer
  documents. A valid URL lets anyone download the image for up to 7 days.
  Truncate URLs at `?` in list views, keep the dashboard behind authentication,
  and don't log query results.
- Show farmer names (`partner_name`) only to authorised users.
