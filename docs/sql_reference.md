# Mavuno Import API — Frequently-Used SQL Reference

Quick-reference queries against the four tables this service owns:
`mavuno_import_intake`, `mavuno_import_image_actions`, `mavuno_import_records`,
`mavuno_import_skipped_updates`.

Notes that apply throughout:
- `write_target = 'odoo_direct_land_information'` on `mavuno_import_intake` means
  the row came from `POST /mavuno/imports/land-information`. Any other value
  (`odoo_direct` or `staging`) means it came from `POST /mavuno/imports/batch`.
- `DELETE`/`UPDATE` statements won't run through read-only BI tools (Metabase
  and similar) — you'll see `"Select statement did not produce a ResultSet"`.
  Use a real DB client (psql, DBeaver, pgAdmin) for anything in the "Mutating"
  sections below.
- Swap the sample date literals for whatever range you actually need.
  
---

## 1. Intake table (`mavuno_import_intake`) — the queue/job table

### Status overview
```sql
SELECT status, count(*) AS n
FROM mavuno_import_intake
GROUP BY status
ORDER BY n DESC;
```

### Status broken down by endpoint (write_target)
```sql
SELECT write_target, status, count(*) AS n
FROM mavuno_import_intake
GROUP BY write_target, status
ORDER BY write_target, status;
```

### Same, scoped to a date range
```sql
SELECT write_target, status, count(*) AS n
FROM mavuno_import_intake
WHERE created_at >= '2026-08-19 00:00:00+00'
  AND created_at <  '2026-08-20 00:00:00+00'
GROUP BY write_target, status
ORDER BY write_target, status;
```

### Failed rows grouped by error message (find the dominant failure mode)
```sql
SELECT write_target, retryable, left(error, 100) AS error_prefix, count(*) AS n
FROM mavuno_import_intake
WHERE status = 'failed'
GROUP BY write_target, retryable, error_prefix
ORDER BY n DESC;
```

### Sample rows for a specific bucket (preview before acting on it)
```sql
SELECT id AS intake_id, record_id, batch_reference, write_target, error, raw_record, created_at
FROM mavuno_import_intake
WHERE status = 'failed'
  AND write_target = 'odoo_direct_land_information'
ORDER BY id
LIMIT 10;
```

### Look up one record by record_id
```sql
SELECT id, record_id, batch_reference, write_target, status, error, raw_record, created_at
FROM mavuno_import_intake
WHERE record_id ILIKE '%<record_id>%'
ORDER BY created_at DESC;
```

### Infer which endpoint a raw_record came from, without relying on write_target
```sql
SELECT id, record_id, write_target,
  CASE
    WHEN raw_record ? 'payload' THEN 'batch endpoint'
    WHEN raw_record ? 'farm_id' AND raw_record ? 'land_information' THEN 'land-information endpoint'
    ELSE 'unrecognized shape'
  END AS inferred_endpoint
FROM mavuno_import_intake
WHERE id = <intake_id>;
```

### Count of land certificates still embedded in a backlog (not yet turned into image actions)
```sql
SELECT count(*)
FROM mavuno_import_intake i,
     jsonb_array_elements(i.raw_record->'land_information') AS land
WHERE i.write_target = 'odoo_direct_land_information'
  AND i.status IN ('queued', 'failed', 'retrying')
  AND land->>'land_certificate_image' IS NOT NULL;
```

### Mutating: scrub old successful payloads (keeps the row, blanks the JSONB)
```sql
UPDATE mavuno_import_intake intake
SET raw_record = jsonb_build_object('_cleanup', true, 'record_id', intake.record_id,
      'batch_reference', intake.batch_reference, 'cleaned_at', NOW()),
    raw_payload = jsonb_build_object('_cleanup', true, 'record_id', intake.record_id,
      'batch_reference', intake.batch_reference, 'cleaned_at', NOW()),
    enriched_payload = NULL,
    mapped_payload = NULL,
    updated_at = NOW()
WHERE intake.status IN ('success', 'skipped')
  AND (
      intake.raw_record ? 'payload'
      OR intake.raw_payload ? 'farmer'
      OR intake.enriched_payload IS NOT NULL
      OR intake.mapped_payload IS NOT NULL
  );
```

### Mutating: delete rows outright (irreversible — see caveats in the doc history / ask before running)
```sql
DELETE FROM mavuno_import_intake
WHERE status = 'success';
```

---

## 2. Image actions table (`mavuno_import_image_actions`)

### Status overview
```sql
SELECT status, count(*) AS n
FROM mavuno_import_image_actions
GROUP BY status
ORDER BY n DESC;
```

### By kind of image (land certificate vs. survey image) and status
```sql
SELECT target_model, image_label, status, count(*) AS n
FROM mavuno_import_image_actions
GROUP BY target_model, image_label, status
ORDER BY target_model, image_label, status;
```

### Attribute rows to an endpoint via their originating intake row
```sql
SELECT
  CASE
    WHEN i.write_target = 'odoo_direct_land_information' THEN 'land-information endpoint'
    WHEN i.write_target IS NOT NULL THEN 'batch endpoint'
    ELSE 'unknown (no intake row)'
  END AS source_endpoint,
  a.status,
  count(*) AS n
FROM mavuno_import_image_actions a
LEFT JOIN mavuno_import_intake i ON i.id = a.intake_id
GROUP BY 1, 2
ORDER BY 1, 2;
```

### Queued (not-yet-processed) actions, with endpoint attribution
```sql
SELECT a.id AS action_id, a.record_id, a.partner_id, a.target_key AS land_id,
       a.image_label, a.status, a.created_at
FROM mavuno_import_image_actions a
JOIN mavuno_import_intake i ON i.id = a.intake_id
WHERE a.status = 'queued'
  AND i.write_target = 'odoo_direct_land_information'
ORDER BY a.created_at;
```

### Full error detail on failed attach attempts
```sql
SELECT id, batch_reference, record_id, partner_id, target_key AS land_id,
       status, error, created_at, updated_at, processed_at
FROM mavuno_import_image_actions
WHERE status = 'failed'
ORDER BY updated_at DESC;
```

---

## 3. Cross-checking against real Odoo data

### Does our recorded status match what's actually in Odoo?
```sql
SELECT
  count(*) FILTER (WHERE a.status = 'success' AND l.land_certificate IS NULL)     AS marked_success_but_missing_in_odoo,
  count(*) FILTER (WHERE a.status = 'failed'  AND l.land_certificate IS NOT NULL) AS marked_failed_but_present_in_odoo,
  count(*) FILTER (WHERE a.status = 'queued')                                      AS still_queued_unprocessed,
  count(*)                                                                        AS total_actions
FROM mavuno_import_image_actions a
LEFT JOIN g2p_land_information l
  ON l.partner_id = a.partner_id AND l.land_id = a.target_key
WHERE a.target_model = 'g2p_land_information'
  AND a.image_label = 'land_certificate';
```

### One farmer's land + certificate rows
```sql
SELECT rp.id, rp.name, gli.land_id, gli.land_certificate, gli.certficate_provided,
       sf.name AS file_name, sf.slug, sf.relative_path, sf.verified_by
FROM res_partner rp
JOIN g2p_land_information gli ON gli.partner_id = rp.id
LEFT JOIN storage_file sf ON sf.id = gli.land_certificate
WHERE rp.id = <partner_id>;
```

---

## 4. Schema/config inspection (rarely needed once known, but useful after any Odoo module upgrade)

### Full column list + nullability for a table
```sql
SELECT column_name, data_type, is_nullable, column_default
FROM information_schema.columns
WHERE table_name = '<table_name>'
ORDER BY ordinal_position;
```

### storage_backend config (real schema uses a JSON blob, not flat columns)
```sql
SELECT id, name, server_env_defaults, base_url_for_files
FROM storage_backend;
```

---

## Known confirmed facts (from live inspection this session, not assumptions)

- `mavuno_import_intake.status` values: `received`, `queued`, `processing`,
  `success`, `skipped`, `retrying`, `failed`.
- `storage_backend.server_env_defaults` is a JSON string with keys like
  `x_backend_type_env_default`, `x_filename_strategy_env_default`,
  `x_mimetype_strategy_env_default` — not flat columns.
- `storage_file.verified_by` (`res_users` FK) is `NOT NULL` — resolved via
  `login = 'admin'`, not a hardcoded id.
- Location hierarchy: `g2p_zone.region`, `g2p_woreda.zone`, `g2p_kebele.woreda`
  are real FK columns (named after the field itself, not `region_id` etc.).
- `g2p_hh_income` codes: `crop`, `gov_ngo`, `livestock`, `other`, `shop`.
- `gender_type` values: `male`, `female` (dynamic table, can grow).
- Filesystem storage_backend on-disk path:
  `<ir.attachment filestore>/storage/<relative_path>` — e.g.
  `~/.local/share/Odoo/filestore/<db_name>/storage/<relative_path>` (verify the
  actual filestore root on whichever host runs Odoo; don't assume `~` resolves
  to the right user).
