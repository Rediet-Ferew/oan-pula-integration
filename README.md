# Mavuno Import API

This package exposes a Mavuno-facing FastAPI service for receiving ATI farmer and
household records in batches.

The API maps the public Mavuno payload into the ATI legacy field layout and stores
both the raw payload and mapped payload in PostgreSQL. It does not call Odoo over
XML-RPC on the batch import path.

## Database storage

`POST /mavuno/imports/batch` inserts records into a staging table. By default the
table is `mavuno_import_records`, and the API creates it automatically when
`MAVUNO_DATABASE_CREATE_TABLES=true`.

Each row stores:

- `raw_payload`: the incoming Mavuno record payload
- `mapped_payload`: the normalized ATI payload produced by `payload_mapper.py`
- extracted searchable columns such as `given_name`, `family_name`,
  `gf_name_eng`, `phone`, `region`, `uid`, and `odk_reference_id`

## Configuration

The API reads configuration from process environment variables. In Docker, keep
the runtime values in `.env`, which is loaded by `docker-compose.yml`.

- `DATABASE_URL`: API-owned PostgreSQL connection URL for intake/audit/staging
  tables, for example `postgresql://user:pass@127.0.0.1:5432/mavuno_import`
- Or set `DATABASE_HOST`, `DATABASE_PORT`, `DATABASE_NAME`, `DATABASE_USER`, and `DATABASE_PASSWORD`
- `ODOO_DATABASE_URL`: Odoo PostgreSQL connection URL used only when
  `MAVUNO_IMPORT_WRITE_TARGET=odoo_direct`. If omitted, it falls back to
  `DATABASE_URL` for backward compatibility.
- Or set `ODOO_DATABASE_HOST`, `ODOO_DATABASE_PORT`, `ODOO_DATABASE_NAME`,
  `ODOO_DATABASE_USER`, and `ODOO_DATABASE_PASSWORD`
- `MAVUNO_DATABASE_TABLE`: staging table name, default `mavuno_import_records`
- `MAVUNO_DATABASE_CREATE_TABLES`: auto-create the staging table, default `true`
- `MAVUNO_INTAKE_ENABLED`: save raw incoming records before processing, default `true`
- `MAVUNO_INTAKE_TABLE`: intake/audit table name, default `mavuno_import_intake`
- `MAVUNO_IMPORT_WRITE_TARGET`: `staging` by default, or `odoo_direct` to write
  directly to Odoo PostgreSQL tables
- `MAVUNO_IMPORT_ALLOW_UPDATES`: when `true`, `odoo_direct` updates existing
  matched partners. When `false`, matched existing partners are not updated; the
  incoming record is stored in `mavuno_import_skipped_updates`.
- `MAVUNO_IMPORT_UPDATE_FIELDS`: existing-partner update allowlist. Use `all`
  for full upsert, or comma/semicolon-separated groups and fields such as
  `names,phones,location,land,crops,livestock,many2many,family_name`. Creates
  always use the full payload.
- `MAVUNO_ASYNC_IMPORT_ENABLED`: when `true`, the API stores incoming records in
  `mavuno_import_intake` as `queued` and Celery workers push them to the target
  database in the background.
- `CELERY_BROKER_URL`: Celery broker URL, for example `redis://redis:6379/0`.
- `CELERY_RESULT_BACKEND`: Celery result backend URL, for example `redis://redis:6379/1`.
- `MAVUNO_WORKER_CONCURRENCY`: Celery worker concurrency, default `2`.
- `MAVUNO_IMAGE_FETCH_ENABLED`: convert image URLs to base64 before mapping, default `true`
- `MAVUNO_IMAGE_FETCH_TIMEOUT_SECONDS`: image download timeout, default `20`
- `MAVUNO_IMAGE_FETCH_MAX_BYTES`: maximum image size in bytes, default `10485760`
- `MAVUNO_IMAGE_RETRY_CACHE_ENABLED`: when `true`, cache fetched land certificate
  images on the VM filesystem for retry, default `false`
- `MAVUNO_IMAGE_RETRY_CACHE_ROOT`: retry cache root folder, default
  `/data/mavuno-image-retry-cache`
- `MAVUNO_IMAGE_RETRY_CACHE_KEEP_SUCCESSFUL`: keep cached files after successful
  Odoo attachment, default `false`
- `MAVUNO_LAND_CERTIFICATE_VM_STORAGE_ENABLED`: when `true`, save land
  certificate images directly to a VM folder and skip Odoo `storage.file`
  attachment, default `false`
- `MAVUNO_LAND_CERTIFICATE_VM_STORAGE_ROOT`: VM folder for direct land
  certificate storage, default `/data/mavuno-land-certificates`
- `MAVUNO_IMAGE_LOCAL_STORAGE_MIN_FREE_BYTES`: fail local image writes that
  would leave less than this many free bytes, default `1073741824`
- `MAVUNO_IMAGE_LOCAL_STORAGE_MIN_FREE_INODES`: fail local image writes that
  would leave less than this many free inodes, default `10000`
- `MAVUNO_IMAGE_LOCAL_STORAGE_ALERT_DISK_PERCENT`: log a warning when local
  image storage disk usage reaches this percent, default `80`
- `MAVUNO_IMAGE_LOCAL_STORAGE_ALERT_INODE_PERCENT`: log a warning when local
  image storage inode usage reaches this percent, default `80`
- `MAVUNO_IMPORT_XMLID`: importer XMLID, default `g2p_odk_importer_ati.fp_odk_import`
- `MAVUNO_API_KEY`: optional API key. When set, protected endpoints require
  `X-Mavuno-Api-Key`.
- `MAVUNO_AUTH_REQUIRED`: set to `true` to fail closed if `MAVUNO_API_KEY` is
  missing.
- `MAVUNO_API_HOST`: FastAPI bind host, default `0.0.0.0`
- `MAVUNO_API_PORT`: FastAPI bind port, default `8010`

For non-Docker local development, set the same variables in your shell before
starting the API.

## Endpoints

- `GET /mavuno/health`
- `GET /mavuno/status` (small browser dashboard)
- `GET /mavuno/status/summary` (aggregate status counts)
- `GET /mavuno/importer`
- `GET /mavuno/imports/template`
- `POST /mavuno/imports/batch`

`GET /mavuno/importer`, `GET /mavuno/imports/template`,
`GET /mavuno/status/summary`, and `POST /mavuno/imports/batch` require the `X-Mavuno-Api-Key` header when
`MAVUNO_API_KEY` is configured. `GET /mavuno/health` stays public for uptime
checks.

Open `/mavuno/status` in a browser to see aggregate import, image-processing,
and staging statuses. If API-key authentication is enabled, enter the key in
the dashboard; it is sent only as a request header and is not persisted.

Example:

```powershell
Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8010/mavuno/imports/batch `
  -Headers @{ "X-Mavuno-Api-Key" = "your-secret-key" } `
  -ContentType "application/json" `
  -InFile .\sample_direct_db_payload.json
```

## Template endpoint

`GET /mavuno/imports/template` returns a complete example payload structure, including:

- `farmer.production.land_information`
- `farmer.production.crop_information`
- `farmer.production.livestock_information`
- `additional_farmers`

Use that endpoint, or the checked-in [json_template.json](json_template.json), as the source of truth for the current request shape.

## Batch request structure

The API expects the batch object directly. Legacy/template responses shaped as
`{"source": "mavuno", "batch_request_template": {...}}` are also accepted for
backward compatibility, but new clients should send the inner batch object only.

```json
{
  "batch_reference": "mavuno-batch-2026-03-19-001",
  "chunk_size": 10,
  "stop_on_error": false,
  "import_xmlid": "g2p_odk_importer_ati.fp_odk_import",
  "records": [
    {
      "record_id": "mavuno-0001",
      "payload": {
        "submission": {
          "submitted_at": "2026-03-19T10:00:00Z",
          "enumerator": {
            "name": "MAVUNO SYNC",
            "external_id": "mavuno-sync",
            "device_id": "mavuno-device-001"
          }
        },
        "household": {
          "is_household_head": true,
          "registration_links": {
            "member_registered": false,
            "head_registered": false,
            "member_reference_id": null
          },
          "summary": {
            "size_of_family": 6,
            "number_of_children": 3,
            "number_of_males": 3,
            "number_of_females": 3
          }
        },
        "farmer": {
          "reference_id": "ABC-1234-5678-9012-3456-789012",
          "national_id": {
            "type": "uid",
            "value": "1234 5678 9012"
          },
          "names": {
            "english": {
              "given": "ABEBE",
              "family": "KASSA",
              "grandfather": "TESFAYE"
            }
          },
          "production": {
            "land_information": [],
            "crop_information": [],
            "livestock_information": []
          }
        },
        "additional_farmers": [
          {
            "relationship_to_head": "Wife"
          },
          {
            "relationship_to_head": "Brother"
          }
        ]
      }
    }
  ]
}
```

## Notes on payloads

- `payload` is the public Mavuno shape, grouped into `submission`, `household`, `farmer`, and `additional_farmers`.
- `land_information`, `crop_information`, and `livestock_information` stay inside each farmer under `production`.
- Only send `additional_farmers` when the main `farmer` is the household head.
- The API converts this cleaner structure into the ATI importer's internal layout before storing it.
- The OpenAPI example, `/mavuno/imports/template`, and `json_template.json` expose the full nested structure.
- `records` accepts a maximum of 10 records per batch request.
- `chunk_size` controls how many records the API processes per response chunk, up to 10.
- Failures are isolated per record. If `stop_on_error` is `false`, the API keeps
  processing the remaining records and reports partial failures.
- For land certificates sent by Mavuno, you can provide inline objects like:

```json
{
  "filename": "cert.pdf",
  "data_base64": "JVBERi0xLjcK..."
}
```

## Direct Odoo table writes

Set `MAVUNO_IMPORT_WRITE_TARGET=odoo_direct` to bypass the staging table and
write the mapped payload directly to the Odoo PostgreSQL tables.

For production, keep API bookkeeping tables in the API database and direct Odoo
writes in the Odoo database:

```text
DATABASE_URL=postgresql://mavuno:change-me@db:5432/mavuno_import
ODOO_DATABASE_URL=postgresql://postgres:change-me@host.docker.internal:5433/odoo_dev?connect_timeout=5
MAVUNO_IMPORT_WRITE_TARGET=odoo_direct
```

With this split, `mavuno_import_intake`, `mavuno_import_image_actions`,
`mavuno_import_skipped_updates`, and the optional `mavuno_import_records`
staging table are stored in the API database. Odoo tables such as
`res_partner`, `g2p_land_information`, and `storage_file` remain in the Odoo
database.

The first direct-write implementation imports the main farmer into `res_partner`
and writes core related rows for `g2p.reg.id`, `g2p.phone.number`,
`g2p.land.information`, `g2p.crop.information`, `g2p.livestock.information`,
enumerator data, locations, and supported many-to-many lookup fields.

Direct SQL does not execute Odoo ORM business logic. Test this mode only against
a disposable copy of the Odoo database until the full mapping and update policy
has been verified.

By default, direct writes update existing partners when one is found by Mavuno
Farmer ID, UID, RID, or FAN. To disable updates while still
capturing incoming matched records, set:

```text
MAVUNO_IMPORT_ALLOW_UPDATES=false
```

With updates disabled, newly unmatched farmers can still be created, but matched
existing farmers are skipped and stored in `mavuno_import_skipped_updates` with
the raw payload, mapped payload, matched partner, and reason.

Incoming records from this API do not populate `Farmer ODK ACK ID`.

## Async Imports

Set `MAVUNO_ASYNC_IMPORT_ENABLED=true` to move Odoo writes out of the HTTP
request path. In this mode, `POST /mavuno/imports/batch` validates the request
shape, stores each record in `mavuno_import_intake` with `status='queued'`, and
submits a Celery task for each record.

The worker then performs the slower work:

- image URL enrichment/base64 conversion
- payload normalization
- Odoo lookup validation such as region, zone, woreda, and kebele matching
- `odoo_direct` writes or staging table writes
- final intake status updates to `success`, `failed`, or `skipped`

This reduces request latency and smooths Odoo database pressure because worker
concurrency can be limited independently of API traffic.

Run a local worker manually:

```powershell
celery -A mavuno_import_api.celery_app:celery_app worker --loglevel=INFO --concurrency=2
```

With Docker Compose, the `worker` and `redis` services are included:

```powershell
docker compose up --build
```

## Run With uv

```bash
uv sync
uv run mavuno-import-api
```

For local development with autoreload:

```bash
uv run uvicorn mavuno_import_api.main:app --host 0.0.0.0 --port 8010 --reload
```

If you are using the Windows virtualenv directly instead of `uv`, run:

```powershell
.\venv\Scripts\uvicorn.exe mavuno_import_api.main:app --app-dir src --host 0.0.0.0 --port 8010 --reload
```

You can also run it as a module:

```bash
uv run python -m mavuno_import_api
```

## Run With Docker

The Docker setup runs the API, worker, Redis, and PostgreSQL. It defaults to
`staging` mode, which stores raw/mapped payloads in the Docker PostgreSQL
database. A plain PostgreSQL container does not include the Odoo schema, so
`odoo_direct` still requires connecting to a real Odoo database.

The containers use environment values from `.env`, including `DATABASE_URL`,
`MAVUNO_IMPORT_WRITE_TARGET`, async settings, image conversion settings, and API
host/port.

Build and start:

```powershell
docker compose up --build
```

Open:

```text
http://127.0.0.1:8010/docs
```

Health check:

```powershell
Invoke-RestMethod http://127.0.0.1:8010/mavuno/health
```

PostgreSQL is exposed on the host at port `5434`:

```text
Host: 127.0.0.1
Port: 5434
Database: mavuno_import
User: mavuno
Password: mavuno
```

Inspect stored records:

```powershell
docker compose exec db psql -U mavuno -d mavuno_import -c "select id, record_id, given_name, family_name, full_name, created_at from mavuno_import_records order by id desc limit 10;"
```

Inspect intake/audit records:

```powershell
docker compose exec db psql -U mavuno -d mavuno_import -c "select id, record_id, status, error, created_at, processed_at from mavuno_import_intake order by id desc limit 10;"
```

Stop containers:

```powershell
docker compose down
```

Remove the database volume too:

```powershell
docker compose down -v
```

## Sending to the Gen 2 registry

Set `MAVUNO_IMPORT_WRITE_TARGET=gen2_intake` and the `MAVUNO_GEN2_*` values listed in
`.env.example`. Any other target writes to Odoo as before.

| Record | What the service sends | When it is in the register |
|---|---|---|
| New farmer | A signed DCI message, which the registry makes an intake form of | Once the form is approved |
| Registered farmer | A change request per section that differs | Once each is approved |
| Additional household farmer | A signed DCI message, after the head is registered | Once the form is approved |

- New farmers go to the Partner API (`data_model=PULA_TO_FARMER_INTAKE`), with the farmer as the
  only item of `message.search_response[0].data.reg_records`, files included. The registry's Pula
  enricher reads it. Its Partner Management must hold the sender (`pula-partner`) and the public
  half of `MAVUNO_GEN2_SIGNING_PRIVATE_KEY_PEM`, under `MAVUNO_GEN2_SIGNING_KID`.
- Updates are change requests, through a service account with the Keycloak role **Data Editor**
  and a first or last name. `scripts/local_gen2_setup.sh` sets both up on a local registry.
- The registry's database login needs `SELECT` on `incoming_raw_data` and
  `incoming_classified_data` too, to follow what was sent.
- A new farmer missing an answer the registry's form requires, such as memberships, is left there
  as a draft (`held_as_draft`, with what is missing). Staff complete and submit it.
- The registry's database is only read.
- Coded values (gender, education, crops and so on) are sent as the registry's Master Data writes
  them, read from the same address. A value it does not hold fails the record, naming the list;
  unknown machinery is dropped with a warning. While Master Data has never answered, batches get 503.
- Location ids come from the registry's Master Data (`MAVUNO_GEN2_MASTER_DATA_URL`), as registries
  differ. Pula may write a kebele code with or without the leading zero, `ET` or `kebele-`.
- The service keeps its own tables in the schema `pula_gen2`, created on first start.
- Start it with `docker compose --profile gen2 up -d`: the profile adds the scheduler (`beat`),
  which retries failures and follows approvals. Without it records stay where they are.
- Run the tests with `python -m pytest tests`.

### The Pula approver

A service account that approves what this service sent, so officers do not have to. It is off
unless `MAVUNO_GEN2_APPROVER_ENABLED=true`, and must not be on in two services at once.

| Record | Approved when | Otherwise |
|---|---|---|
| New farmer | It has a farm id, a location, and a national ID no other farmer holds | Left for an officer |
| Update | It does not change the national ID or the farm id | Left for an officer |

- It never rejects. What it did is in `pula_gen2.approver_review`.
- It passes over anything this service did not send, whatever the record says.
- Approvals go through AWE, which must list the account on both stages. A change request does not
  tell AWE it came from Pula, so the account is listed on **every** farmer and household change
  request. `scripts/local_gen2_approver.sh` sets this up on a local registry.
