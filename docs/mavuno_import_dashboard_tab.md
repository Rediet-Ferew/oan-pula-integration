# Import Service Status Tab: Complete Guide

A dashboard tab for monitoring the Mavuno import service, investigating
failures, and listing or exporting records without writing SQL by hand.

| | |
|---|---|
| Dashboard repo | `~/farmer-profile-dashboard/go-land-update` (Next.js, Elysia, `pg`, Recharts) |
| Tab key / label | `mavuno-import` / Import Service Status (in the Admin Info group) |
| Data source | Live Postgres `socialregistrydb`, through the dashboard's `farmerPool` (`lib/database.ts`) |
| Tables read | `mavuno_import_intake`, `mavuno_import_image_actions`; section 7 also reads Odoo tables |

This guide replaces `docs/dashboard_spec.md`. The SQL was written from the code
and has not been run on the live database, so test it as described in section 10.

## Contents

1. [Rules and prerequisites](#1-rules-and-prerequisites)
2. [Tab layout](#2-tab-layout)
3. [KPI cards](#3-kpi-cards)
4. [Charts](#4-charts)
5. [Tables](#5-tables)
6. [Records explorer: summaries, lists and exports](#6-records-explorer-summaries-lists-and-exports)
7. [Pula data in Odoo (optional section)](#7-pula-data-in-odoo-optional-section)
8. [Where each common question is answered](#8-where-each-common-question-is-answered)
9. [Implementation](#9-implementation)
10. [Testing and rollout](#10-testing-and-rollout)
11. [Later additions](#11-later-additions)

---

## 1. Rules and prerequisites

### 1.1 Rules

- **Slow queries on `mavuno_import_intake` can stop imports.** The import service
  runs `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` for each record, and that needs
  an exclusive lock. A long-running read makes it wait, and all other work on the
  table then waits behind it. This caused the outage on 2026-10-18. The risk
  remains until the import service runs its schema checks once per process.
  Keep every query fast and indexed.
- **Payload columns are read in one place only:** the single-record view (section 6.6),
  and only with permission. They are `raw_record`, `raw_payload`,
  `enriched_payload`, `mapped_payload` and `image_payload`.
- **Signed image links are always removed** before error text or payloads are
  shown or exported. Use `mavuno_redact_urls()` (section 1.4).
- **The tab is read-only.** No `INSERT`, `UPDATE`, `DELETE` or DDL.
- **Charts refresh every 60 seconds at most.** The records explorer runs only
  when the user clicks **Apply**.
- **Admin roles only.** Exports and the payload view need their own permissions
  (section 9.1).
- **Keep NIDP verification errors out of this tab.** National ID check results
  (`g2p_reg_id.description`) come from the separate NIDP/Fayda service, and the
  existing **NIDP & Farmer ID** tab covers them.

### 1.2 Indexes

Run at a quiet time, one statement at a time, outside a transaction:

```sql
CREATE INDEX CONCURRENTLY IF NOT EXISTS mavuno_import_intake_created_at_idx
  ON mavuno_import_intake (created_at);
CREATE INDEX CONCURRENTLY IF NOT EXISTS mavuno_import_intake_processed_at_idx
  ON mavuno_import_intake (processed_at);
CREATE INDEX CONCURRENTLY IF NOT EXISTS mavuno_import_image_actions_created_at_idx
  ON mavuno_import_image_actions (created_at);
```

Check that they're valid (`indisvalid` = `true`):

```sql
SELECT c.relname, i.indisvalid
FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid
WHERE c.relname IN ('mavuno_import_intake_created_at_idx',
                    'mavuno_import_intake_processed_at_idx',
                    'mavuno_import_image_actions_created_at_idx');
```

If one is `false`, drop it with `DROP INDEX CONCURRENTLY <name>;` and create it again.

### 1.3 Read access

Replace `<dashboard_user>` with the dashboard's `FARMER_DB_USER`:

```sql
GRANT SELECT ON mavuno_import_intake, mavuno_import_image_actions TO <dashboard_user>;
```

### 1.4 Helper functions

Create these once in `socialregistrydb`. They keep the category rules and the
link redaction in one place instead of repeating them in every query.

```sql
-- Groups an error message into a category. Edit only here.
CREATE OR REPLACE FUNCTION mavuno_failure_category(err text)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT CASE
    WHEN err IS NULL THEN NULL
    WHEN err ILIKE 'Manually marked failed%' OR err ILIKE 'Superseded%'
      THEN 'Manual cleanup'
    WHEN err ILIKE '%Request has expired%'
      OR (err ILIKE 'Image processing failed during fetch%' AND err ILIKE '%403%')
      THEN 'Expired image link'
    WHEN err ILIKE 'Owned land_information entries must include a land certificate image%'
      THEN 'Certificate missing'
    WHEN err ILIKE 'Image processing failed%'
      THEN 'Image processing (other)'
    WHEN err ILIKE 'Location match not found%' OR err ILIKE 'Ambiguous location code%'
      OR err ILIKE 'Missing required location value%' OR err ILIKE '%registered woreda%'
      THEN 'Location mismatch'
    WHEN err ILIKE 'Could not resolve%'
      THEN 'Unknown code (crop, livestock or lookup)'
    WHEN err ILIKE 'No matching farmer found%'
      THEN 'Farmer not found'
    WHEN err ILIKE '%matched different partners%'
      THEN 'Conflicting identifiers'
    WHEN err ILIKE 'additional%farmers[%' OR err ILIKE 'other%household%members[%'
      OR err ILIKE '%household%' OR err ILIKE '%membership%'
      THEN 'Household'
    WHEN err ILIKE 'Farmer payload must include%' OR err ILIKE 'land_information%'
      OR err ILIKE 'Owned land_information%' OR err ILIKE '%must be%' OR err ILIKE '%is required%'
      THEN 'Payload validation'
    WHEN err ~* '(timed out|timeout|connection|temporar|unavailable|gateway)'
      THEN 'Network / transient'
    WHEN err = '''payload'''
      THEN 'System bug (legacy routing)'
    ELSE 'Other'
  END
$$;

-- Removes the signature part of any URL (everything after "?").
CREATE OR REPLACE FUNCTION mavuno_redact_urls(t text)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT regexp_replace(t, '(https?://[^?[:space:];"]*)\?[^[:space:];"]*',
                        '\1?<signature removed>', 'g')
$$;

-- Turns an error message into a pattern, so near-identical errors group together.
CREATE OR REPLACE FUNCTION mavuno_error_pattern(err text)
RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
  SELECT regexp_replace(left(mavuno_redact_urls(err), 150),
                        '[0-9A-Za-z/_-]*[0-9]{3,}[0-9A-Za-z/_-]*', '<N>', 'g')
$$;
```

Test them:

```sql
SELECT mavuno_failure_category('Location match not found for kebele: 0701101711'),  -- Location mismatch
       mavuno_redact_urls('source=https://x.s3.amazonaws.com/a.webp?X-Amz-Date=1&X-Amz-Signature=2; reason=403'),
       mavuno_error_pattern('Location match not found for kebele: 0701101711');
```

### 1.5 Terms

| Term | Meaning |
|---|---|
| `queued` | Saved, waiting for a worker |
| `processing` | A worker is on it now |
| `retrying` | Temporary error; retried up to 3 times |
| `success` | Written to Odoo |
| `skipped` | The farmer exists and this service must not change them (for example an ODK farmer) |
| `failed` | Permanent failure; see `error` |
| Farmer batch | `write_target = 'odoo_direct'` (`POST /mavuno/imports/batch`) |
| Land information | `write_target = 'odoo_direct_land_information'` (`POST /mavuno/imports/land-information`) |
| Row vs unique record | Pula can resend a record, so one `record_id` can have several rows. Business numbers use unique records; load numbers use rows. |
| Mavuno farm ID | `record_id` without the `mavuno-` prefix |
| Day | Ethiopian time (`Africa/Addis_Ababa`) |

### 1.6 Status colours

The same colours as the service's `/mavuno/status` page.

| Status | Colour |
|---|---|
| success | `#2f8f63` |
| failed | `#c95042` |
| queued, received | `#d39a32` |
| processing | `#e0b75c` |
| retrying | `#9670c9` |
| skipped | `#82908a` |

### 1.7 Category owners

Show this next to every category chart.

| Category | Owner | Action |
|---|---|---|
| Expired image link | Pula and ATI | Pula resends with fresh links; ATI keeps the queue short |
| Certificate missing | ATI, then Pula | Mostly a known bug when farmers are re-sent; after the fix, only genuinely missing certificates remain |
| Location mismatch | Pula or data team | Correct the codes, or add missing kebeles |
| Unknown code | Pula or data team | Correct the code, or add it to Odoo's list |
| Payload validation, Household, Conflicting identifiers | Pula | Fix the data and resend |
| Farmer not found | Pula | Send the farmer record before the land update |
| Network / transient, Image processing (other), System bug, Other | ATI | Investigate |
| Manual cleanup | ATI | Information only |

---

## 2. Tab layout

```
┌─────────────────────────────────────────────────────────────────────────┐
│ A. QUEUE HEALTH        8 KPI cards                          (live, 60s) │
├─────────────────────────────────────────────────────────────────────────┤
│ B. OUTCOMES, LAST 7 DAYS   5 KPI cards                                  │
├────────────────────────────────────┬────────────────────────────────────┤
│ C1 Daily intake by status          │ C2 Throughput, last 48 hours       │
├────────────────────────────────────┼────────────────────────────────────┤
│ C3 Failures by category (donut)    │ C4 Failure categories per day      │
├────────────────────────────────────┼────────────────────────────────────┤
│ C5 Backlog by received day         │ C6 Processing delay (p50 / p90)    │
├────────────────────────────────────┴────────────────────────────────────┤
│ T1 Top failure reasons  (click a row → explorer, filtered)              │
├────────────────────────────────────┬────────────────────────────────────┤
│ T2 Failing location codes          │ T3 Stuck and overdue rows          │
├────────────────────────────────────┼────────────────────────────────────┤
│ C7 Image processing per day        │ C8 Image failure reasons           │
├────────────────────────────────────┴────────────────────────────────────┤
│ E. RECORDS EXPLORER   Summary | Top reasons | Records | Lookup | Export │
├─────────────────────────────────────────────────────────────────────────┤
│ F. PULA DATA IN ODOO (optional)   KPI cards + ID-generation queue       │
└─────────────────────────────────────────────────────────────────────────┘
```

Charts use fixed time windows, so they load fast and are cached. The explorer
(section 6) is where you choose a date range, status, endpoint or category.

---

## 3. KPI cards

### 3.1 Row A: queue health (`mavunoKpiSummary`)

| Card | Field | Amber | Red | Why it matters |
|---|---|---|---|---|
| Queued | `queued` | | | Size of the backlog |
| Oldest queued (hours) | `oldest_queued_hours` | over 6 | over 48 | Image links expire 7 days after signing |
| Time to clear queue (hours) | `hours_to_clear` | over 48 | over 120 | At the current speed, will the backlog clear before links expire? |
| Processed, last hour | `processed_last_hour` | | 0 while queued > 0 | Workers have stopped |
| Failed, last hour | `failed_last_hour` | | over half of processed | A sudden failure spike |
| Stuck in processing | `stuck_processing` | | over 0 | A worker died or a lock is held |
| Retrying, overdue | `retrying_overdue` | | over 0 | The retry did not run |
| Received today | `received_today` | | | Is Pula sending today? |

```sql
WITH pending AS (
  SELECT count(*) FILTER (WHERE status = 'queued') AS queued,
         count(*) FILTER (WHERE status = 'processing'
                            AND updated_at < now() - interval '10 minutes') AS stuck_processing,
         count(*) FILTER (WHERE status = 'retrying'
                            AND next_retry_at < now() - interval '15 minutes') AS retrying_overdue,
         min(created_at) FILTER (WHERE status = 'queued') AS oldest_queued
  FROM mavuno_import_intake
  WHERE status IN ('queued', 'retrying', 'processing')
),
recent AS (
  SELECT count(*) AS processed_last_hour,
         count(*) FILTER (WHERE status = 'failed') AS failed_last_hour
  FROM mavuno_import_intake
  WHERE processed_at >= now() - interval '1 hour'
),
today AS (
  SELECT count(*) AS received_today
  FROM mavuno_import_intake
  WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'Africa/Addis_Ababa')
                      AT TIME ZONE 'Africa/Addis_Ababa'
)
SELECT p.queued, p.stuck_processing, p.retrying_overdue,
       round((extract(epoch FROM now() - p.oldest_queued) / 3600)::numeric, 1) AS oldest_queued_hours,
       r.processed_last_hour, r.failed_last_hour, t.received_today,
       CASE WHEN r.processed_last_hour > 0
            THEN round(p.queued::numeric / r.processed_last_hour, 1) END AS hours_to_clear
FROM pending p, recent r, today t
```

### 3.2 Row B: outcomes for records received in the last 7 days (`mavunoOutcome7d`)

Counts unique records. A record that failed and later succeeded counts as a success.

| Card | Field | Red when |
|---|---|---|
| Unique records received | `unique_records` | |
| Success rate | `success_pct` | below 80% |
| Still failed | `failed` | |
| Expired image links | `expired_links` | over 0 |
| Duplicate submissions | `duplicated_records` | |

```sql
WITH per_record AS (
  SELECT record_id,
         count(*) AS attempts,
         bool_or(status = 'success') AS any_success,
         bool_or(status = 'skipped') AS any_skipped,
         bool_or(status IN ('received','queued','processing','retrying')) AS any_pending,
         bool_or(status = 'failed' AND mavuno_failure_category(error) = 'Expired image link') AS expired
  FROM mavuno_import_intake
  WHERE created_at >= now() - interval '7 days' AND record_id IS NOT NULL
  GROUP BY record_id
)
SELECT count(*) AS unique_records,
       count(*) FILTER (WHERE any_success) AS success,
       count(*) FILTER (WHERE NOT any_success AND any_skipped) AS skipped,
       count(*) FILTER (WHERE NOT any_success AND NOT any_skipped AND any_pending) AS pending,
       count(*) FILTER (WHERE NOT any_success AND NOT any_skipped AND NOT any_pending) AS failed,
       count(*) FILTER (WHERE expired AND NOT any_success) AS expired_links,
       count(*) FILTER (WHERE attempts > 1) AS duplicated_records,
       round(100.0 * count(*) FILTER (WHERE any_success) / nullif(count(*), 0), 1) AS success_pct
FROM per_record
```

---

## 4. Charts

### C1. Daily intake by status (`mavunoDailyStatus`)
- **Chart:** stacked bars per day over 14 days, coloured by status. Add a toggle for Farmer batch, Land information or Both, and a line for failure % on a second axis (failed ÷ total, worked out in the browser).
- **Shows:** whether failures are rising, and whether Pula sent less than usual on any day.

```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       CASE WHEN write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       count(*) AS total,
       count(DISTINCT record_id) AS unique_records,
       count(*) FILTER (WHERE status = 'success') AS success,
       count(*) FILTER (WHERE status = 'failed') AS failed,
       count(*) FILTER (WHERE status = 'skipped') AS skipped,
       count(*) FILTER (WHERE status IN ('received','queued','processing','retrying')) AS pending
FROM mavuno_import_intake
WHERE created_at >= now() - interval '14 days'
GROUP BY 1, 2
ORDER BY 1, 2
```

### C2. Throughput (`mavunoThroughput`)
- **Chart:** stacked area per hour over 48 hours (success, failed, skipped).
- **Shows:** a flat line at zero means the workers stalled. Compare it with the "Stuck in processing" card.

```sql
SELECT date_trunc('hour', processed_at) AS hour,
       count(*) FILTER (WHERE status = 'success') AS success,
       count(*) FILTER (WHERE status = 'failed') AS failed,
       count(*) FILTER (WHERE status = 'skipped') AS skipped
FROM mavuno_import_intake
WHERE processed_at >= now() - interval '48 hours'
GROUP BY 1
ORDER BY 1
```

### C3. Failures by category (`mavunoFailureCategories`)
- **Chart:** donut over 7 days, with the owner table from section 1.7 next to it. Clicking a slice opens the explorer filtered to that category.
- **Shows:** whether the failures are Pula's data or ATI's system.

```sql
SELECT mavuno_failure_category(error) AS category,
       count(*) AS failed_rows,
       count(DISTINCT record_id) AS unique_records
FROM mavuno_import_intake
WHERE status = 'failed' AND created_at >= now() - interval '7 days'
GROUP BY 1
ORDER BY failed_rows DESC
```

### C4. Failure categories per day (`mavunoFailureCategoriesDaily`)
- **Chart:** stacked bars per day over 14 days, one colour per category.
- **Shows:** when a problem started. For example, "Expired image link" jumping on one day points to a backlog or late sending.

```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       mavuno_failure_category(error) AS category,
       count(*) AS failed_rows
FROM mavuno_import_intake
WHERE status = 'failed' AND created_at >= now() - interval '14 days'
GROUP BY 1, 2
ORDER BY 1, 2
```

### C5. Backlog by received day (`mavunoBacklogByDay`)
- **Chart:** bars per received day, stacked by queued, processing and retrying. Days more than 5 days ago are shown in red.
- **Shows:** which days' records are still waiting and at risk of expired links.

```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS received_day,
       count(*) FILTER (WHERE status = 'queued') AS queued,
       count(*) FILTER (WHERE status = 'processing') AS processing,
       count(*) FILTER (WHERE status = 'retrying') AS retrying,
       count(DISTINCT record_id) AS unique_records
FROM mavuno_import_intake
WHERE status IN ('queued', 'processing', 'retrying')
GROUP BY 1
ORDER BY 1
```

### C6. Processing delay (`mavunoProcessingDelay`)
- **Chart:** two lines per processing day over 14 days, median and 90th percentile hours from received to processed, with a red reference line at 120 hours.
- **Shows:** how long records wait. Above 120 hours, image links start expiring.

```sql
SELECT (processed_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS processed_day,
       round((extract(epoch FROM percentile_cont(0.5) WITHIN GROUP (ORDER BY processed_at - created_at)) / 3600)::numeric, 1) AS median_hours,
       round((extract(epoch FROM percentile_cont(0.9) WITHIN GROUP (ORDER BY processed_at - created_at)) / 3600)::numeric, 1) AS p90_hours
FROM mavuno_import_intake
WHERE processed_at >= now() - interval '14 days'
GROUP BY 1
ORDER BY 1
```

### C7. Image processing per day (`mavunoImageStatus`)
- **Chart:** stacked bars per day over 7 days (success, failed, other).
- **Shows:** whether land certificates are being attached after farmers are imported.

```sql
SELECT (created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       count(*) FILTER (WHERE status = 'success') AS success,
       count(*) FILTER (WHERE status = 'failed') AS failed,
       count(*) FILTER (WHERE status NOT IN ('success', 'failed')) AS other
FROM mavuno_import_image_actions
WHERE created_at >= now() - interval '7 days'
GROUP BY 1
ORDER BY 1
```

### C8. Image failure reasons (`mavunoImageFailureReasons`)
- **Chart:** horizontal bars, top 10 over 7 days.

Image download failures before import (for example expired links) fail the whole
record, so they appear in C3 rather than here. Label the chart to make that clear.

```sql
SELECT mavuno_error_pattern(coalesce(substring(error FROM 'reason=(.*)$'), error)) AS reason,
       count(*) AS failed
FROM mavuno_import_image_actions
WHERE status = 'failed' AND created_at >= now() - interval '7 days'
GROUP BY 1
ORDER BY failed DESC
LIMIT 10
```

---

## 5. Tables

### T1. Top failure reasons (`mavunoTopFailureReasons`)
- **Table:** endpoint, category, reason, failed rows, unique records. Clicking a row opens the explorer filtered to that reason.

```sql
SELECT CASE WHEN write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       mavuno_failure_category(error) AS category,
       mavuno_error_pattern(error) AS reason,
       count(*) AS failed_rows,
       count(DISTINCT record_id) AS unique_records
FROM mavuno_import_intake
WHERE status = 'failed' AND created_at >= now() - interval '7 days'
GROUP BY 1, 2, 3
ORDER BY failed_rows DESC
LIMIT 15
```

### T2. Failing location codes (`mavunoFailingLocationCodes`)
- **Table:** level, code, unique records over 14 days. Share it with the data team to add or fix codes.

```sql
SELECT substring(error FROM 'Location match not found for ([a-z_]+):') AS level,
       substring(error FROM 'Location match not found for [a-z_]+: ([^ ]+)') AS code,
       count(DISTINCT record_id) AS unique_records
FROM mavuno_import_intake
WHERE status = 'failed'
  AND created_at >= now() - interval '14 days'
  AND error LIKE 'Location match not found%'
GROUP BY 1, 2
ORDER BY unique_records DESC
LIMIT 50
```

### T3. Stuck and overdue rows (`mavunoStuckRows`)
- **Table:** an empty table means healthy. Any row here needs action.

```sql
SELECT id AS intake_id,
       replace(record_id, 'mavuno-', '') AS mavuno_farm_id,
       status, retry_count,
       round((extract(epoch FROM now() - updated_at) / 60)::numeric) AS minutes_since_update,
       next_retry_at,
       mavuno_redact_urls(left(error, 200)) AS error
FROM mavuno_import_intake
WHERE (status = 'processing' AND updated_at < now() - interval '10 minutes')
   OR (status = 'retrying' AND next_retry_at < now() - interval '15 minutes')
ORDER BY updated_at
LIMIT 100
```

---

## 6. Records explorer: summaries, lists and exports

These are the checks run by hand most often. The explorer replaces them with
filters and buttons.

### 6.1 Filters (shared by all views)

| Filter | Control | Parameter | Default |
|---|---|---|---|
| Received from / to | Date pickers (Ethiopian days) | `$1` from, `$2` to (exclusive) | Last 7 days |
| Status | Multi-select | `$3` `text[]` or `NULL` | All |
| Endpoint | Select | `$4` `odoo_direct`, `odoo_direct_land_information` or `NULL` | Both |
| Failure category | Select (values from section 1.7) | `$5` or `NULL` | All |
| Farm ID or record ID | Text | `$6` or `NULL` | |
| Batch reference | Text | `$7` or `NULL` | |
| Reason pattern | Set by clicking a row in T1 | `$8` or `NULL` | |

The browser converts dates to timestamps in Ethiopian time. For example, the
**from** date 2026-10-26 becomes `2026-10-26 00:00:00+03`, and the **to** date
2026-11-04 becomes `2026-11-05 00:00:00+03`.

Limit the range to 92 days. Every view below shares this filter:

```sql
WHERE i.created_at >= $1 AND i.created_at < $2
  AND ($3::text[] IS NULL OR i.status = ANY($3::text[]))
  AND ($4::text IS NULL OR i.write_target = $4)
  AND ($5::text IS NULL OR mavuno_failure_category(i.error) = $5)
  AND ($6::text IS NULL OR i.record_id = 'mavuno-' || regexp_replace(btrim($6), '^mavuno-', ''))
  AND ($7::text IS NULL OR i.batch_reference = $7)
  AND ($8::text IS NULL OR mavuno_error_pattern(i.error) = $8)
```

### 6.2 Quick views (preset filters)

| Button | Filters it sets | Extra columns |
|---|---|---|
| Today, by status | Today; Summary view | |
| Since a date, by date and endpoint | From = chosen date; Summary view | |
| Failed since a date | Status = failed; Records view | |
| Queued now | Status = queued; all dates | |
| Today's failures | Today; status = failed | |
| Expired image links (for Pula to resend) | Category = Expired image link | `link_signed_at`, `days_signed_before_received` (section 6.5) |
| Certificate missing | Category = Certificate missing | |
| Location mismatches | Category = Location mismatch | |
| Top reasons since a date | Top reasons view | |

### 6.3 Summary view: counts by date, endpoint and status

Shows a table with a total row added in the browser, plus a stacked bar chart of
the same data. **Export CSV** downloads the table.

```sql
SELECT (i.created_at AT TIME ZONE 'Africa/Addis_Ababa')::date AS day,
       CASE WHEN i.write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       count(*) AS total,
       count(DISTINCT i.record_id) AS unique_records,
       count(*) FILTER (WHERE i.status = 'success') AS success,
       count(*) FILTER (WHERE i.status = 'failed') AS failed,
       count(*) FILTER (WHERE i.status = 'skipped') AS skipped,
       count(*) FILTER (WHERE i.status = 'queued') AS queued,
       count(DISTINCT i.record_id) FILTER (WHERE i.status = 'queued') AS unique_queued,
       count(*) FILTER (WHERE i.status = 'processing') AS processing,
       count(*) FILTER (WHERE i.status = 'retrying') AS retrying,
       count(*) FILTER (WHERE i.status = 'received') AS received
FROM mavuno_import_intake i
/* shared WHERE from 6.1 */
GROUP BY 1, 2
ORDER BY 1 DESC, 2
```

### 6.4 Top reasons view

Lists failure reasons for the chosen filters. **Show records** on a row opens the
Records view with that reason set (`$8`).

```sql
SELECT CASE WHEN i.write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       mavuno_failure_category(i.error) AS category,
       mavuno_error_pattern(i.error) AS reason,
       count(*) AS failed_rows,
       count(DISTINCT i.record_id) AS unique_records,
       min(i.id) AS example_intake_id
FROM mavuno_import_intake i
/* shared WHERE from 6.1, plus: */  AND i.status = 'failed'
GROUP BY 1, 2, 3
ORDER BY failed_rows DESC
LIMIT 50
```

### 6.5 Records view: list and export

**List (100 rows per page).** Use keyset paging: `$9` is the last `intake_id`
shown (`NULL` on the first page) and `$10` is the page size. Don't use `OFFSET`.

```sql
SELECT i.id AS intake_id,
       replace(i.record_id, 'mavuno-', '') AS mavuno_farm_id,
       i.record_id,
       i.batch_reference,
       CASE WHEN i.write_target = 'odoo_direct_land_information'
            THEN 'Land information' ELSE 'Farmer batch' END AS endpoint,
       i.status,
       mavuno_failure_category(i.error) AS failure_category,
       mavuno_redact_urls(left(i.error, 500)) AS error,
       i.retry_count,
       i.partner_id,
       i.created_at AT TIME ZONE 'Africa/Addis_Ababa' AS received_at,
       i.processed_at AT TIME ZONE 'Africa/Addis_Ababa' AS processed_at,
       to_timestamp(substring(i.error FROM 'X-Amz-Date=([0-9]{8}T[0-9]{6})Z'),
                    'YYYYMMDD"T"HH24MISS')::timestamp AS link_signed_at_utc
FROM mavuno_import_intake i
/* shared WHERE from 6.1, plus: */  AND ($9::bigint IS NULL OR i.id < $9)
ORDER BY i.id DESC
LIMIT $10
```

`link_signed_at_utc` is set only for expired-link failures. When shown next to
`received_at`, it tells Pula how old the link already was when they sent the record.

**Columns shown:** Mavuno farm ID, status, category, error, received, processed,
retries, endpoint. Clicking a row opens the record view (6.6).

**CSV export:**
- **Same filters**, same columns, sorted by `intake_id` ascending, and read in
  pages of 2,000 using `i.id > $9 ORDER BY i.id LIMIT 2000`.
- **At most 100,000 rows.** If the limit is reached, the last line of the file says
  the export was cut off.
- **File name:** `mavuno-records_<from>_<to>_<status>.csv`.
- **Never includes payloads.** URLs in `error` are always redacted.
- **Needs the `mavunoRecordsExport` permission** (section 9.1), and each export is
  logged with the user, filters and row count.
- **Two export buttons:**
  - **Export for Pula:** only `mavuno_farm_id`, `failure_category`, `error`,
    `received_at` and `link_signed_at_utc`. This is the resend list.
  - **Export full:** every column listed above.

### 6.6 Single record view

Opens from any row. Shows the record's details, then every other attempt for the
same `record_id`, then the payload, which needs the `mavunoRecordPayload` permission.

```sql
-- Details and payload ($1 = intake_id). Leave out the payload column without permission.
SELECT id AS intake_id, record_id, batch_reference, write_target, status,
       mavuno_failure_category(error) AS failure_category,
       mavuno_redact_urls(error) AS error,
       retry_count, partner_id, partner_name,
       created_at, updated_at, processed_at, next_retry_at,
       mavuno_redact_urls(raw_record::text)::jsonb AS payload
FROM mavuno_import_intake
WHERE id = $1;

-- Every attempt for the same record
SELECT id AS intake_id, status, mavuno_redact_urls(left(error, 300)) AS error,
       created_at, processed_at
FROM mavuno_import_intake
WHERE record_id = (SELECT record_id FROM mavuno_import_intake WHERE id = $1)
ORDER BY created_at DESC;
```

- Show the payload in a collapsible JSON viewer with a **Copy** button.
- Payloads older than the cleanup period (2 days for successful records) show
  `{"_cleanup": true, ...}`. Say so in the viewer.
- Add a **Copy as SQL filter** button that copies `record_id = '<record_id>'`.

### 6.7 Lookup view: paste farm IDs

A text box takes one ID per line, either `ET-…` or `mavuno-ET-…`, up to 500 IDs.
The results show each ID's intake history and whether it exists in Odoo.

```sql
-- Intake history ($1 = text[] of pasted IDs). Uses the record_id index only.
WITH ids AS (
  SELECT DISTINCT
         regexp_replace(btrim(v), '^mavuno-', '') AS mavuno_farm_id,
         'mavuno-' || regexp_replace(btrim(v), '^mavuno-', '') AS record_id
  FROM unnest($1::text[]) AS v
  WHERE btrim(v) <> ''
)
SELECT ids.mavuno_farm_id,
       count(i.id) AS attempts,
       count(i.id) FILTER (WHERE i.status = 'success') AS successes,
       count(i.id) FILTER (WHERE i.status = 'failed') AS failures,
       (array_agg(i.status ORDER BY i.created_at DESC))[1] AS latest_status,
       (array_agg(mavuno_redact_urls(left(i.error, 300)) ORDER BY i.created_at DESC)
          FILTER (WHERE i.status = 'failed'))[1] AS latest_error,
       max(i.created_at) AS last_received,
       CASE WHEN count(i.id) = 0 THEN 'Not received' END AS note
FROM ids
LEFT JOIN mavuno_import_intake i ON i.record_id = ids.record_id
GROUP BY ids.mavuno_farm_id
ORDER BY ids.mavuno_farm_id;

-- Odoo profile for the same IDs
WITH ids AS (
  SELECT DISTINCT regexp_replace(btrim(v), '^mavuno-', '') AS mavuno_farm_id
  FROM unnest($1::text[]) AS v
  WHERE btrim(v) <> ''
)
SELECT ids.mavuno_farm_id,
       rp.id AS partner_id, rp.name, rp.is_farmer, rp.active, rp.state,
       nullif(rp.farmer_id, '') AS farmer_id,
       CASE WHEN rp.id IS NULL THEN 'Not in Odoo'
            WHEN rp.is_farmer = 'yes' THEN 'Farmer profile found'
            ELSE 'Partner found, not a farmer' END AS result
FROM ids
LEFT JOIN g2p_id_type typ ON typ.name = 'Mavuno Farmer ID'
LEFT JOIN g2p_reg_id reg ON reg.id_type = typ.id AND reg.value = ids.mavuno_farm_id
LEFT JOIN res_partner rp ON rp.id = reg.partner_id
ORDER BY result, ids.mavuno_farm_id;
```

Join the two results on `mavuno_farm_id` in the browser. If one ID matches two
Odoo partners, flag it as a duplicate. The **Export CSV** button downloads the
combined table.

---

## 7. Pula data in Odoo (optional section)

These checks read Odoo tables, not the import service, and the problems they show
are not import errors. Label the section clearly. It can also go in the existing
Pula tab, which already has `pulaFarmersOverTime` for farmers created per week, so
don't repeat that chart.

### 7.1 KPI cards (`mavunoOdooPulaChecks`, refresh every 15 minutes)

| Card | Field | Meaning |
|---|---|---|
| Pula farmers in Odoo | `pula_farmers` | |
| Without a national ID | `no_national_id` | No UID, RID or FAN. The import requires one, so this should be 0. |
| Without a primary language | `no_language` | The language code didn't match Odoo's language list (see the API guide's language section) |
| Local names but no language | `other_names_no_language` | Local-language names stored with no indication of the language |
| Without a unique ID | `no_unique_id` | The ID-generation job hasn't run for them |
| Without a farmer ID | `no_farmer_id` | Needs a unique ID and approval |
| Invalid farmer ID `FR-` | `invalid_farmer_id` | Approved while the unique ID was empty |

```sql
WITH pula AS (
  SELECT rp.*
  FROM res_partner rp
  JOIN g2p_import_source src ON src.id = rp.rec_import_source
  WHERE lower(src.code) = 'pula' AND rp.is_farmer = 'yes' AND NOT rp.is_group
)
SELECT count(*) AS pula_farmers,
       count(*) FILTER (WHERE NOT EXISTS (
         SELECT 1 FROM g2p_reg_id gid JOIN g2p_id_type t ON t.id = gid.id_type
         WHERE gid.partner_id = pula.id AND t.name IN ('UID', 'RID', 'FAN')
           AND nullif(btrim(gid.value), '') IS NOT NULL)) AS no_national_id,
       count(*) FILTER (WHERE pula."primary_Language" IS NULL) AS no_language,
       count(*) FILTER (WHERE pula."primary_Language" IS NULL
                          AND pula.first_name_other IS NOT NULL) AS other_names_no_language,
       count(*) FILTER (WHERE nullif(pula.unique_id, '') IS NULL) AS no_unique_id,
       count(*) FILTER (WHERE nullif(btrim(pula.farmer_id), '') IS NULL) AS no_farmer_id,
       count(*) FILTER (WHERE pula.farmer_id = 'FR-') AS invalid_farmer_id
FROM pula
```

### 7.2 Farmer ID generation queue (`mavunoIdGenerationQueue`)
- **Chart:** bars by task status, with "last change" next to each bar.
- **Shows:** if every task is `PENDING` with 0 attempts, no worker is processing
  the queue, which is why Pula farmers have no unique ID or farmer ID.

```sql
SELECT task_status,
       count(*) AS tasks,
       max(number_of_attempts) AS max_attempts,
       min(queued_datetime) AS oldest_queued,
       max(write_date) AS last_change
FROM g2p_que_background_task
WHERE worker_type = 'id_generation_request_worker'
GROUP BY 1
ORDER BY tasks DESC
```

### 7.3 Pula farmers by primary language (`mavunoPulaLanguages`)
- **Chart:** horizontal bars. A large "(none)" bar means the language-code fix is still needed.

```sql
SELECT coalesce(l.name::text, '(none)') AS language,
       count(*) AS farmers
FROM res_partner rp
JOIN g2p_import_source src ON src.id = rp.rec_import_source
LEFT JOIN g2p_lang l ON l.id = rp."primary_Language"
WHERE lower(src.code) = 'pula' AND rp.is_farmer = 'yes' AND NOT rp.is_group
GROUP BY 1
ORDER BY farmers DESC
```

---

## 8. Where each common question is answered

| Question we keep asking | Where in the tab |
|---|---|
| How many records by status? | Explorer → Summary (choose the dates) |
| Records since a date, by date and endpoint | Explorer → quick view "Since a date, by date and endpoint" |
| Queued vs unique queued, failed and success since a date | Explorer → Summary (`queued`, `unique_queued` columns) |
| Most common errors | T1 (last 7 days) or Explorer → Top reasons (any dates) |
| Top 10 errors | T1 |
| Failed records with Mavuno ID, error and date sent | Explorer → Records, status = failed, **Export** |
| Today's failed records with payloads | Explorer → quick view "Today's failures" → click a row (6.6) |
| Is the queue moving? How long until it clears? | Row A KPIs, C2, C5 |
| Records stuck in processing | Row A "Stuck in processing", T3 |
| Image links expired before processing | Row B "Expired image links", C4, quick view "Expired image links" |
| List of records for Pula to resend | Quick view "Expired image links" → **Export for Pula** |
| "Owned land … certificate image" errors | Quick view "Certificate missing" |
| Which location codes fail | T2 |
| Are these farm IDs in the intake or in Odoo? | Explorer → Lookup |
| Duplicate submissions | Row B "Duplicate submissions"; Summary `total` vs `unique_records` |
| Is the land-information endpoint receiving anything? | C1 with the endpoint toggle; Summary filtered to Land information |
| Pula farmers without a national ID or language | Section 7.1 |
| Why Pula farmers have no farmer ID | Section 7.1 and 7.2 |
| NIDP errors such as "Error occurred when retrieving data for registration" | Not here: **NIDP & Farmer ID** tab |

---

## 9. Implementation

### 9.1 Register the tab and its permissions

Create `migrations/042_mavuno_import_tab.sql`. Check that `042` is still the next
number before adding it.

```sql
-- Registers the Import Service Status tab. Run after 041_farmer_review_tab.sql.
INSERT INTO dashboard_tabs (key, name, sort_order)
VALUES ('mavuno-import', 'Import Service Status', 58)
ON CONFLICT (key) DO NOTHING;

-- Charts and KPIs: shown to any role that has the tab.
INSERT INTO dashboard_components
  (tab_id, key, name, display_label, chart_title, component_type, query_key, scope_policy, is_default, sort_order)
SELECT t.id, v.key, v.name, v.name, v.name, v.component_type, v.query_key, 'global', TRUE, v.sort_order
FROM dashboard_tabs t
CROSS JOIN (VALUES
  ('mavuno-kpi-summary',          'Queue Health',               'kpi',   'mavunoKpiSummary',             10),
  ('mavuno-outcome-7d',           'Outcomes, Last 7 Days',      'kpi',   'mavunoOutcome7d',              20),
  ('mavuno-daily-status',         'Daily Intake by Status',     'chart', 'mavunoDailyStatus',            30),
  ('mavuno-throughput',           'Throughput',                 'chart', 'mavunoThroughput',             40),
  ('mavuno-failure-categories',   'Failures by Category',       'chart', 'mavunoFailureCategories',      50),
  ('mavuno-failure-cat-daily',    'Failure Categories per Day', 'chart', 'mavunoFailureCategoriesDaily', 60),
  ('mavuno-backlog-by-day',       'Backlog by Received Day',    'chart', 'mavunoBacklogByDay',           70),
  ('mavuno-processing-delay',     'Processing Delay',           'chart', 'mavunoProcessingDelay',        80),
  ('mavuno-top-failures',         'Top Failure Reasons',        'chart', 'mavunoTopFailureReasons',      90),
  ('mavuno-failing-locations',    'Failing Location Codes',     'chart', 'mavunoFailingLocationCodes',  100),
  ('mavuno-stuck-rows',           'Stuck and Overdue Rows',     'chart', 'mavunoStuckRows',             110),
  ('mavuno-image-status',         'Image Processing',           'chart', 'mavunoImageStatus',           120),
  ('mavuno-image-failures',       'Image Failure Reasons',      'chart', 'mavunoImageFailureReasons',   130)
) AS v(key, name, component_type, query_key, sort_order)
WHERE t.key = 'mavuno-import'
ON CONFLICT (tab_id, key) DO NOTHING;

-- Explorer, export, payload view and Odoo checks: off by default, granted per role.
-- query_key is a permission name here, not a chart query.
INSERT INTO dashboard_components
  (tab_id, key, name, display_label, chart_title, component_type, query_key, scope_policy, is_default, sort_order)
SELECT t.id, v.key, v.name, v.name, v.name, v.component_type, v.query_key, 'global', FALSE, v.sort_order
FROM dashboard_tabs t
CROSS JOIN (VALUES
  ('mavuno-records-explorer',     'Records Explorer',           'chart', 'mavunoRecordsExplorer',       200),
  ('mavuno-records-export',       'Export Records',             'chart', 'mavunoRecordsExport',         210),
  ('mavuno-record-payload',       'View Record Payloads',       'chart', 'mavunoRecordPayload',         220),
  ('mavuno-odoo-pula-checks',     'Pula Data in Odoo',          'kpi',   'mavunoOdooPulaChecks',        300),
  ('mavuno-id-generation-queue',  'Farmer ID Generation Queue', 'chart', 'mavunoIdGenerationQueue',     310),
  ('mavuno-pula-languages',       'Pula Farmers by Language',   'chart', 'mavunoPulaLanguages',         320)
) AS v(key, name, component_type, query_key, sort_order)
WHERE t.key = 'mavuno-import'
ON CONFLICT (tab_id, key) DO NOTHING;
```

### 9.2 Chart queries (`lib/chart-queries.ts`)

Add each query from sections 3, 4, 5 and 7 to `CHART_QUERIES` under its query key,
without the `--- DYNAMIC_FILTERS ---` marker.

In `server/elysia-app.ts`, make sure the three permission-only keys are never run as
queries. Add them to the exclusions in `runnableChartNames` (around line 265):

```ts
const MAVUNO_PERMISSION_ONLY = new Set(['mavunoRecordsExplorer', 'mavunoRecordsExport', 'mavunoRecordPayload'])
// inside runnableChartNames:
if (tab === 'mavuno-import' && MAVUNO_PERMISSION_ONLY.has(chartName)) return false
```

Add `mavunoKpiSummary` and `mavunoStuckRows` to `REALTIME_CHARTS` (around line 177)
for a 30-second cache. Some paths skip the cache entirely for realtime charts
(around lines 2210, 2457 and 2545), so check which path this tab uses first.

`pg` can return counts and rounded numbers as strings, so convert them with
`Number(...)` in the browser.

### 9.3 Routes (`server/elysia-app.ts`)

| Method and path | Permission | Returns |
|---|---|---|
| `GET /dashboard/mavuno-import` | tab | Chart group: `runAuthorizedDashboardGroup('mavuno-import', query, auth, set)` |
| `POST /dashboard/mavuno-import/summary` | `mavunoRecordsExplorer` | Section 6.3 rows |
| `POST /dashboard/mavuno-import/reasons` | `mavunoRecordsExplorer` | Section 6.4 rows |
| `POST /dashboard/mavuno-import/records` | `mavunoRecordsExplorer` | Section 6.5 page, plus `next_cursor` |
| `POST /dashboard/mavuno-import/records/export` | `mavunoRecordsExport` | Streamed CSV |
| `GET /dashboard/mavuno-import/records/:id` | `mavunoRecordsExplorer`; the payload also needs `mavunoRecordPayload` | Section 6.6 |
| `POST /dashboard/mavuno-import/lookup` | `mavunoRecordsExplorer` | Section 6.7 |

Follow the existing code. Each explorer route should:

1. Return `401` if there is no user.
2. Resolve the policy with `resolveDashboardPolicy(auth.role)`. If it fails, return `503`.
3. Check `policyAllowsTab(policy, 'mavuno-import')` and
   `policyAllowsChart(policy, '<permission key>', 'mavuno-import')`, and return `403` if either fails.
4. Check the inputs on the server:
   - the date range is 92 days or less
   - statuses and endpoints come from fixed lists
   - the category is one of the section 1.7 values
   - the lookup has at most 500 IDs
   - the page size is at most 200
5. Run SQL with parameters only, using `dashboardQuery(farmerPool, sql, values)`
   (`lib/dashboard-query.ts`, `lib/database.ts`), so the dashboard's statement timeout applies.
6. Never cache explorer results in the shared cache.

For the CSV export, copy the `POST /data/export` route (around lines 2076–2180):

- Use the `ReadableStream` response, `csvRow` and `csvEscape` from `lib/farmer-export.ts`.
- Read in keyset batches of 2,000 rows, up to 100,000 rows in total.
- If the export stops part-way, add a closing line saying so.
- Log the export the same way that route does: user, filters, row count and duration.
- Send `Content-Disposition: attachment` and `Cache-Control: private, no-store`.

### 9.4 Component (`components/mavuno-import-charts.tsx`)

Base the component on `components/pula-charts.tsx` and `components/nidp-statuses-charts.tsx`.

```tsx
const CHART_NAMES = [
  'mavunoKpiSummary', 'mavunoOutcome7d', 'mavunoDailyStatus', 'mavunoThroughput',
  'mavunoFailureCategories', 'mavunoFailureCategoriesDaily', 'mavunoBacklogByDay',
  'mavunoProcessingDelay', 'mavunoTopFailureReasons', 'mavunoFailingLocationCodes',
  'mavunoStuckRows', 'mavunoImageStatus', 'mavunoImageFailureReasons',
  'mavunoOdooPulaChecks', 'mavunoIdGenerationQueue', 'mavunoPulaLanguages',
]

const { data: dashboardData, loading, error } = useChartGroupData(CHART_NAMES, {}, initialData, {
  enabled: isActive,
  endpoint: '/api/dashboard/mavuno-import',
  debounceMs: 0,
  cacheTtlMs: 60 * 1000,
  refreshIntervalMs: 60 * 1000,
})
```

- The server returns only the charts the role is allowed to see. Hide any widget
  with no data key instead of showing an empty card.
- **Charts:**
  - stacked bars and areas use Recharts `stackId`
  - the donut uses `PieChart`
  - the delay reference line uses `ReferenceLine y={120}`
  - KPI cards use `KPICard` with the colour rules from section 3
- **Explorer:**
  - Put it in a separate child component that calls the explorer routes with `fetch`.
  - Show it only when the policy includes `mavunoRecordsExplorer`. Show the export
    buttons only with `mavunoRecordsExport`, and the payload viewer only with `mavunoRecordPayload`.
  - It loads only when the user clicks **Apply**, with no automatic refresh.
  - Keep the filters in the URL query string, so a filtered view can be shared as a link.
- **Clicking charts:** a slice in C3, a row in T1 or a day in C1 sets the explorer
  filters and scrolls to the explorer.

### 9.5 Add it to the dashboard

`components/dashboard-client.tsx`:

1. Import `MavunoImportCharts` and pick an icon (for example `Activity` from `lucide-react`).
2. Add it under the `admin-info` children, after `pula` (around line 95):
   ```ts
   { value: "mavuno-import", label: "Import Service Status", icon: Activity },
   ```
3. Add a `mavunoImportInitialData` prop (around lines 137 and 162).
4. Add `&& activeTab !== "mavuno-import"` to the condition on line 1245.
5. Add the tab content next to Pula's (around line 1421):
   ```tsx
   <TabsContent value="mavuno-import" className="space-y-4 animate-tab-fade"
     id="tab-content-mavuno-import"
     forceMount={loadedTabs.includes('mavuno-import') ? true : undefined}>
     {loadedTabs.includes('mavuno-import') ? (
       <MavunoImportCharts initialData={mavunoImportInitialData}
         isActive={activeTab === "mavuno-import"} />
     ) : (<TabSkeleton />)}
   </TabsContent>
   ```

`app/page.tsx`:

1. Add `'mavuno-import'` to `DASHBOARD_GROUP_TABS` (line 17).
2. Declare `let mavunoImportInitialData: any`.
3. Add `else if (tab === 'mavuno-import') mavunoImportInitialData = data` (around line 172).
4. Pass `mavunoImportInitialData={mavunoImportInitialData}` (around line 191).

`components/account-management.tsx`, so the tab can be granted:

```ts
{ value: "mavuno-import", label: "Import Service Status", group: ADMIN_INFO_GROUP },  // around line 45
"mavuno-import": Activity,                                                           // around line 76
```

---

## 10. Testing and rollout

### 10.1 Testing

1. **Check the helper functions** with the test query in section 1.4.
2. **Check each query's plan.** Run `EXPLAIN (ANALYZE, BUFFERS)` on every query at a
   quiet time. Date-filtered queries should use the new indexes, and the lookup
   should use `mavuno_import_intake_record_id_idx`. Each query should take about a
   second or less. Don't release any that take several seconds.
3. **Confirm the numbers.** The Summary view for a single day should match:
   ```sql
   SELECT status, count(*) FROM mavuno_import_intake
   WHERE created_at >= '<day> 00:00:00+03' AND created_at < '<next day> 00:00:00+03'
   GROUP BY status;
   ```
4. **Check redaction.** No exported file or screen may contain `X-Amz-Signature`.
   Search an export for it.
5. **Check permissions.** A role without the tab gets `403` from every route. A
   role without `mavunoRecordsExport` gets `403` from the export route.
6. **Check the export limit.** An export over 100,000 rows ends with the cut-off line.
7. **Check for locks.** With the tab open during imports, this should show no
   dashboard sessions blocking others:
   ```sql
   SELECT pid, usename, wait_event_type, pg_blocking_pids(pid) AS blocked_by, left(query, 80)
   FROM pg_stat_activity
   WHERE datname = current_database() AND wait_event_type = 'Lock';
   ```
8. **Check the "Other" category.** If it's large, look at T1 and add patterns to
   `mavuno_failure_category()`.

### 10.2 Rollout order

1. Create the indexes, grant access and create the helper functions (section 1).
2. Deploy the import service fix for the per-record schema checks, if it's ready.
3. Run the migration and deploy the dashboard.
4. Grant the tab to admin roles. Grant export and payload view only to named people.
5. Watch `pg_stat_activity` and import throughput for the first hour.

To switch it off, remove the tab from the roles. If it causes load problems, set
`refreshIntervalMs` to `0`.

---

## 11. Later additions

| Addition | What it needs |
|---|---|
| Redis queue vs database queue. A large gap shows stale or lost tasks, as on 2026-10-18. | The import API must report `llen mavuno_import` and `hlen unacked` |
| Worker status (online, concurrency, active tasks) | The import API must report Celery `inspect` results |
| Database lock alerts | The dashboard's database user needs the `pg_monitor` role |
| Table health (dead rows, last vacuum) | `pg_stat_user_tables`; refresh every 15 minutes |
| Saved filters per user | Store them in the account database |
| Daily email or Slack summary | Uses the KPI queries; a separate job |

The Pula integration is being rebuilt on the OAN Farmer Registry. This tab covers
the current Odoo import service only, so the new integration will need its own
monitoring.
