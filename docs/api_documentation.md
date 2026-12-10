# Mavuno Import API — Integration Guide

<!-- REVIEW before sending: fill in the production base URL and confirm how the API key is shared. -->

## About this guide

This guide is for the Pula/Mavuno development team who send farmer data to the ATI
farmer registry. It sets out what the API accepts, how each field is validated,
what happens to a record after it is sent, and how to fix and re-send records
that fail.

Use it to:

- **Build or update the integration:** sections 4–7 describe every field and rule.
- **Understand responses:** section 8 explains what a response means and which
  checks happen later, in the background.
- **Fix failed records:** sections 6, 7 and 9 explain the most common failure
  causes, such as expired image links, location mismatches and invalid IDs, and
  how to re-send.

This guide covers the API's contract only. How ATI manages farmer records
afterwards (approvals, farmer IDs, national ID verification) is outside its scope.

If this guide and the live API ever disagree, contact the ATI team. The
`GET /mavuno/imports/template` endpoint (section 10) always returns an
up-to-date example payload.

## Overview

This API receives farmer records from Mavuno and registers them in the ATI farmer
registry. There are two endpoints for submitting data:

| Endpoint | Purpose |
|---|---|
| `POST /mavuno/imports/batch` | Create or update a **full farmer record**: identity, demographics, location, household, land, crops and livestock. |
| `POST /mavuno/imports/land-information` | Add or update **land parcels only**, for a farmer who **already exists** in the registry. |

Base URL: `https://<host>` (provided separately).

## Contents

1. [General rules](#1-general-rules)
2. [Authentication](#2-authentication)
3. [How records are processed](#3-how-records-are-processed)
4. [`POST /mavuno/imports/batch`](#4-post-mavunoimportsbatch)
5. [`POST /mavuno/imports/land-information`](#5-post-mavunoimportsland-information)
6. [Land item rules (both endpoints)](#6-land-item-rules-both-endpoints)
7. [Images](#7-images)
8. [Responses and errors](#8-responses-and-errors)
9. [Re-sending records](#9-re-sending-records)
10. [Helper endpoints](#10-helper-endpoints)
11. [Known limitations](#11-known-limitations)

---

## 1. General rules

- Send JSON with `Content-Type: application/json`.
- Each request carries **1–10 records**. Send more in multiple requests.
- Each record is validated and processed **independently**: one bad record does
  not reject the others in the same request.
- Field names are case-sensitive. Enum values (gender, education, ownership type…)
  are case-insensitive, and spaces are treated as underscores
  (`"Mixed Farming"` → `mixed_farming`).
- Dates are ISO 8601 (`YYYY-MM-DD` or a full datetime such as
  `2026-08-13T16:31:21Z`) in the **Gregorian** calendar unless stated otherwise.

## 2. Authentication

Every request to the import endpoints must include the API key:

```
X-Mavuno-Api-Key: <your key>
```

A missing or wrong key returns `401 {"detail": "Invalid or missing API key."}`.

## 3. How records are processed

The API works **asynchronously**:

1. When a request arrives, each record is stored and queued, and the response
   comes back straight away with each record's `status` set to `queued`.
2. Background workers then validate each record, download its images and write
   it to the registry. Depending on load, this can take from a few seconds to
   several hours.

So a `200` response with `"status": "queued"` means **received**, not
**imported**. Validation errors in the payload content (missing names, unknown
kebele, invalid national ID…) are found during background processing, not in
the HTTP response. Section 8 shows what *is* checked straight away.

<!-- REVIEW before sending: clients currently cannot query a record's final outcome
through the API. Decide how Pula learns about failures (e.g. a periodic failure
report from ATI), and describe it here. -->

Because processing happens later, **image links must remain valid until the
record has been processed**. See section 7.

---

## 4. `POST /mavuno/imports/batch`

### 4.1 Request envelope

```json
{
  "batch_reference": "mavuno-batch-2026-10-23-001",
  "chunk_size": 10,
  "stop_on_error": false,
  "records": [
    { "record_id": "mavuno-ET-fff45d46fdd73a94-1", "payload": { } }
  ]
}
```

| Field | Required | Notes |
|---|---|---|
| `batch_reference` | No | Free text for your own tracking. Recommended. |
| `chunk_size` | No | 1–10, default 10. Only affects how results are grouped in the response. |
| `stop_on_error` | No | Default `false`. If `true`, stops at the first record that cannot be stored. |
| `records` | **Yes** | 1–10 items. |
| `records[].record_id` | No, but strongly recommended | Your ID for this record. Use `mavuno-<farm_id>`, for example `mavuno-ET-fff45d46fdd73a94-1`. ATI uses it to trace a record when investigating issues. |
| `records[].payload` | **Yes** | The farmer submission (below). |

`import_xmlid` is also accepted but should not be sent; the server applies its own default.

### 4.2 The `payload` object

```json
{
  "source_metadata": { "farm_id": "ET-fff45d46fdd73a94-1" },
  "submission": {
    "submitted_at": "2026-08-13T16:31:21Z",
    "enumerator": { "name": "Abebe Anja" }
  },
  "household": {
    "is_household_head": true,
    "summary": { "size_of_family": 4, "number_of_children": 2, "number_of_males": 3, "number_of_females": 1 }
  },
  "farmer": { },
  "additional_farmers": [ ],
  "other_household_members": [ ],
  "survey_images": [ ]
}
```

| Field | Required | Rule |
|---|---|---|
| `source_metadata.farm_id` | **Yes** | The Mavuno Farmer ID. This is the main key used to recognise the farmer on later updates. |
| `submission.submitted_at` | **Yes** | Valid ISO date or datetime (the data-collection date). |
| `submission.enumerator.name` | **Yes** | Enumerator's name. |
| `submission.enumerator.external_id`, `.device_id`, `.coordinator`, `.organization`, `.app_version` | No | Stored for reference. |
| `submission.response_id` | No | Stored for reference. |
| `household.is_household_head` | **Yes** | `true`/`false` (or `"yes"`/`"no"`). Whether the main `farmer` heads the household. |
| `household.summary.size_of_family` | **Yes** | Whole number ≥ 0. |
| `household.summary.number_of_children` | **Yes** | Whole number ≥ 0. |
| `household.summary.number_of_males` | **Yes** | Whole number ≥ 0. |
| `household.summary.number_of_females` | **Yes** | Whole number ≥ 0. |
| `farmer` | **Yes** | The main farmer (section 4.3). |
| `additional_farmers` | No | Other household members who are **farmers** (section 4.4). Only used when `is_household_head` is `true`. |
| `other_household_members` | No | Household members who are **not** farmers (section 4.5). Only used when `is_household_head` is `true`. |
| `survey_images` | No | Additional survey photos (section 7). |

### 4.3 The `farmer` object

#### Names (required)

```json
"names": {
  "english": { "given": "Fasha", "family": "Bijo", "grandfather": "Turaka" },
  "other":   { "given": "ፋሻ", "family": "ብጆ", "grandfather": "ቱራቃ" }
}
```

| Field | Rule |
|---|---|
| `names.english.given` | **Required.** More than 1 character. Letters (any script), spaces, hyphens and apostrophes only: no digits or other punctuation. |
| `names.english.family` | **Required.** Same rule. This is the **father's name** in the Ethiopian naming convention. |
| `names.english.grandfather` | **Required.** Same rule. |
| `names.english.full_name` | No. If omitted, it is built from the three parts. |

A **local-language name is also required**. Which block depends on
`location.primary_language_code`:

- `"am"` (Amharic) → `names.amharic.given`, `.family` and `.grandfather`, all required, same rule.
- Any other language code → `names.other.given`, `.family` and `.grandfather`, all required, same rule.

#### Primary language codes

<!-- REVIEW before sending: these ISO codes are the contract we want, but the API
currently stores the language only when the value matches Odoo's g2p_lang codes,
which are language names ("Amharic", "Afaan Oromoo", ...). The code-to-Odoo mapping
must ship before this table is sent. Dawuro and Gofa are not in g2p_lang yet:
decide whether to add them to Odoo or map them to "Other". -->

| `primary_language_code` | Language | Local name goes in |
|---|---|---|
| `am` | Amharic | `names.amharic` |
| `om` | Afaan Oromoo | `names.other` |
| `ti` | Tigrinya | `names.other` |
| `wal` | Wolaytta | `names.other` |
| `stv` | Silte | `names.other` |
| `gmv` | Gamo | `names.other` |
| `kbr` | Kafa | `names.other` |
| `sgw` | Gurage | `names.other` |
| `sid` | Sidamo | `names.other` |
| `aa` | Afar | `names.other` |
| `so` | Somali | `names.other` |
| `hdy` | Hadiyya | `names.other` |
| `drs` | Gedeo | `names.other` |
| `dwr` | Dawuro | `names.other` |
| `gof` | Gofa | `names.other` |

#### National ID (required)

```json
"national_id": { "type": "rid", "value": "10018339320383920260813160959" }
```

| `type` | `value` format |
|---|---|
| `uid` | 12 digits. Spaces are optional (`1618 4959 3103` and `161849593103` are both accepted). |
| `rid` | Exactly 29 digits. |
| `fan` | Exactly 16 digits. |

`type` is case-insensitive. Send only these three types.

#### Demographics (required)

| Field | Rule |
|---|---|
| `demographics.gender` | **Required.** Currently `male` or `female`. |
| `demographics.birthdate` | Gregorian ISO date (`1982-04-15`). Either this or `age` is required. |
| `demographics.age` | Whole number, **15–100**. If `birthdate` is not sent, a birthdate is derived from it. |
| `demographics.marital_status` | **Required.** `single`, `married`, `divorced` or `widowed`. |
| `demographics.education` | **Required.** `illiterate`, `read_write`, `basic`, `intermediary` or `higher_education`. `read_and_write` and `can_read_write` are also accepted as `read_write`. |
| `demographics.is_psnp_user` | **Required.** `true`/`false` (or `"yes"`/`"no"`). |
| `demographics.is_disabled` | No. `true`/`false`. |

#### Contact (required)

```json
"contact": {
  "has_personal_phone": false,
  "phones": [ { "number": "+251924052127", "type": "other" } ]
}
```

- At least one phone is **required**, and every phone needs a `type`.
- At least one phone must have `type` `primary` or `other` **and** a number matching
  `^\+?251[79]\d{8}$`: an optional `+`, then `251`, then `7` or `9`, then 8 more digits.
  Examples: `251911000111`, `+251924052127`. Local formats such as `0911000111` are rejected.
- `has_personal_phone` and `email` are optional.

#### Location (required)

```json
"location": {
  "region_code": "ET08",
  "zone_code": "ET0802",
  "woreda_code": "ET080219",
  "kebele_code": "70203888013",
  "primary_language_code": "gmv",
  "coordinates": [38.7578, 8.9806]
}
```

| Field | Rule |
|---|---|
| `region_code`, `zone_code`, `woreda_code`, `kebele_code` | **All required.** Each must match a location in the registry **by code or by name**. Numeric codes are matched with or without an `ET` prefix and leading zeros. |
| *(hierarchy)* | The four must form a real hierarchy: the zone must belong to the region, the woreda to the zone, the kebele to the woreda. A valid kebele that belongs to a different woreda is rejected. |
| `primary_language_code` | **Required.** See the language table above. |
| `coordinates` | No. `[longitude, latitude]` or `{"longitude": …, "latitude": …}`. |
| `other_woreda`, `other_kebele` | No. Free text. |

#### Livelihood (required)

| Field | Rule |
|---|---|
| `livelihood.farming_type` | **Required.** `crop_farming`, `livestock_farming` or `mixed_farming`. |
| `livelihood.income_sources` | **Required**, at least one. Codes: `crop`, `livestock`, `gov_ngo`, `shop`, `other`. `mixed_farming` is accepted and stored as `crop` + `livestock`; `government_ngo_support` is accepted as `gov_ngo`. |
| `livelihood.other_income_source` | No. Free text when `other` is used. |

#### Production (optional)

All three arrays are optional. If sent, every item is validated.

| Array | Item fields |
|---|---|
| `production.land_information` | See section 6. |
| `production.crop_information` | `crop_code` (**required**; must match a crop in the registry, otherwise the whole record fails), `crop_date` (ISO date). |
| `production.livestock_information` | `livestock_code` (**required**; must match a livestock type in the registry, otherwise the whole record fails), `count` (whole number). |

Other optional `production` fields: `crop_water_sources`, `livestock_water_sources`
(arrays of codes), `inputs.uses_fertilizer` / `uses_pesticide` / `uses_insecticide` /
`uses_improved_seed` (booleans), `machinery.has_access` (boolean),
`machinery.types` (array), `finance.has_access` (boolean), `finance.sources` (array).

#### Memberships (optional)

`memberships.primary_cooperative`, `memberships.cooperative_union`:
`{ "is_member": true, "code": "...", "other_name": "..." }`.
`memberships.farmer_cluster`: `{ "is_member": true, "primary_commodity": "...", "role": "..." }`.

#### Other optional `farmer` fields

`reference_id`: your own reference for this person.

### 4.4 `additional_farmers`: farmers in the same household

<!-- REVIEW before sending: confirm the household import (household_import.py, currently
uncommitted on the celery-tasks branch) is deployed to production. If it is not, replace
this section with "accepted but not yet saved". -->

Used only when `household.is_household_head` is `true`. The main farmer becomes
the household head, and each additional farmer is registered as a farmer and
linked to the household.

Each item uses **the same structure as `farmer`**, plus:

| Field | Required | Notes |
|---|---|---|
| `relationship_to_head` | Recommended | For example `Wife`, `Husband`, `Son`, `Brother`. Defaults to `Member`. Cannot be `Head`. |
| `membership_reference_id` | Recommended | A stable ID for this person in your system. It is used to recognise the same person on re-sends. |
| `source_metadata.farm_id` | No | The member's own Mavuno Farmer ID, if they have one. |

- Every additional farmer must pass the same validation as the main farmer
  (names, national ID, phone, demographics, livelihood…).
- These fields are **inherited from the head** if not sent: location,
  `primary_language_code`, household summary, enumerator and submission date.
- An additional farmer cannot be marked as household head, and a person cannot
  belong to two households.
- **If any additional farmer fails validation, the whole record fails**, and
  nothing from it is saved. The error names the member, for example `additional_farmers[1]: …`.

### 4.5 `other_household_members`: non-farmers in the household

Used only when `household.is_household_head` is `true`.

```json
"other_household_members": [
  {
    "membership_reference_id": "hh-001-child-1",
    "relationship_to_head": "Son",
    "gender": "male",
    "birthdate": "2010-05-12",
    "names": {
      "english_full_name": "Dawit Fasha Bijo",
      "amharic_full_name": "ዳዊት ፋሻ ብጆ",
      "other_full_name": null
    }
  }
]
```

| Field | Required | Notes |
|---|---|---|
| `names.english_full_name` | **Yes** | Same character rule as farmer names. |
| `gender` | **Yes** | `male` or `female`. |
| `birthdate` | No | ⚠️ **Ethiopian calendar** (`YYYY-MM-DD` EC), unlike every other date in this API. Cannot be in the future. |
| `names.amharic_full_name`, `names.other_full_name` | No | |
| `relationship_to_head` | Recommended | Defaults to `Member`. |
| `membership_reference_id` | Recommended | Without it, the person is recognised on re-sends by name + gender + birthdate, so correcting any of those creates a new person. |
| `is_farmer` | No | Must not be `true`. Farmers go in `additional_farmers`. |

### 4.6 Complete minimal example

```json
{
  "batch_reference": "mavuno-batch-2026-10-23-001",
  "records": [
    {
      "record_id": "mavuno-ET-fff45d46fdd73a94-1",
      "payload": {
        "source_metadata": { "farm_id": "ET-fff45d46fdd73a94-1" },
        "submission": {
          "submitted_at": "2026-08-13T16:31:21Z",
          "enumerator": { "name": "Abebe Anja" }
        },
        "household": {
          "is_household_head": true,
          "summary": { "size_of_family": 4, "number_of_children": 2, "number_of_males": 3, "number_of_females": 1 }
        },
        "farmer": {
          "national_id": { "type": "rid", "value": "10018339320383920260813160959" },
          "names": {
            "english": { "given": "Fasha", "family": "Bijo", "grandfather": "Turaka" },
            "other":   { "given": "ፋሻ", "family": "ብጆ", "grandfather": "ቱራቃ" }
          },
          "demographics": {
            "gender": "male", "age": 44, "marital_status": "married",
            "education": "illiterate", "is_psnp_user": false
          },
          "contact": {
            "has_personal_phone": false,
            "phones": [ { "number": "+251924052127", "type": "other" } ]
          },
          "location": {
            "region_code": "ET08", "zone_code": "ET0802", "woreda_code": "ET080219",
            "kebele_code": "70203888013", "primary_language_code": "gmv"
          },
          "livelihood": { "farming_type": "crop_farming", "income_sources": ["crop", "livestock"] },
          "production": {
            "land_information": [
              {
                "land_id": "071005016/01320",
                "kebele_code": "70203888013",
                "ownership_type": "owner",
                "total_land_area": 0.5286,
                "land_certificate_image": "https://<signed-url-to-certificate-image>"
              }
            ]
          }
        }
      }
    }
  ]
}
```

---

## 5. `POST /mavuno/imports/land-information`

Adds or updates land parcels for a farmer who **already exists** in the
registry. This endpoint never creates a farmer.

### 5.1 Request

```json
{
  "batch_reference": "mavuno-land-batch-2026-10-23-001",
  "chunk_size": 10,
  "stop_on_error": false,
  "records": [
    {
      "record_id": "mavuno-ET-e950bafec3b1311a-1",
      "farm_id": "ET-e950bafec3b1311a-1",
      "national_id": { "type": "fan", "value": "3285072089067986" },
      "land_information": [
        {
          "land_id": "AM/CC/49/25/1744/1",
          "kebele_code": "70203888013",
          "ownership_type": "owner",
          "total_land_area": 0.8,
          "land_certificate_image": "https://<signed-url-to-certificate-image>"
        }
      ]
    }
  ]
}
```

The envelope (`batch_reference`, `chunk_size`, `stop_on_error`, 1–10 `records`)
follows the same rules as the batch endpoint.

| Field | Required | Notes |
|---|---|---|
| `record_id` | **Yes** | Use `mavuno-<farm_id>`. |
| `farm_id` | **Yes** | Mavuno Farmer ID; used first to find the farmer. |
| `national_id` | **Yes** | `{type, value}`, same formats as section 4.3. Used to find the farmer if `farm_id` does not match. |
| `land_information` | **Yes**, at least 1 | Every item must have a `land_id` (checked immediately; see section 8). Other rules are in section 6. |

### 5.2 Matching and outcomes

- The farmer is found by `farm_id` first, then by `national_id`.
- If `farm_id` and `national_id` match **different** farmers, the record fails
  rather than guessing.
- If no farmer matches, the record fails with
  `No matching farmer found by farm_id or national_id.` Send the farmer through
  the batch endpoint first.
- Farmers originally registered through ATI's own field app (ODK) are not
  modified. The record is `skipped` with a reason.

---

## 6. Land item rules (both endpoints)

| `ownership_type` | Required in the item | If invalid or missing |
|---|---|---|
| `owner` | `land_id`, `total_land_area` **> 0**, a kebele (`kebele_code` or `kebele`), and `land_certificate_image` | The **whole record fails**. |
| `tenant`, `family_gift` | `total_land_area` **> 0** | Missing `land_id` is allowed. Kebele and certificate are optional. |

- Accepted synonyms: `rental` / `renting` → `tenant`.
  Any other value fails the record, including `crop_share` / `crop_sharing`, unless
  `ownership_type` is listed in `MAVUNO_RELAXED_VALIDATIONS` (then they are stored as
  `crop_share` and follow the non-owner rules).
- `total_land_area` must be at most **50** hectares. If `total_land_area` is listed in
  `MAVUNO_RELAXED_VALIDATIONS`, an area of exactly `0` is also accepted.
- If a kebele is given, it must belong to the **farmer's registered woreda**.
- Sending an existing `land_id` for the same farmer **updates** that parcel; it
  does not create a duplicate.
- Optional item fields: `other_kebele`, `certificate` (boolean: certificate
  provided), `narlais_match`.

---

## 7. Images

Images can be sent in two ways:

- **A URL** (string), for example a signed S3 link. The API downloads it during background processing.
- **Inline**: `{ "filename": "certificate.jpg", "data_base64": "<base64>" }`.

| Image | Where |
|---|---|
| Land certificate | `production.land_information[].land_certificate_image` |
| Survey photos | `payload.survey_images`: `[{ "label": "farmer_photo", "url": "https://…" }]` (or `data_base64` in place of `url`) |

Rules:

- **If an image cannot be downloaded, the whole record fails.** Common causes
  are an expired link (`403 Request has expired`), a broken link, a timeout
  (20 seconds) or a file over **10 MB**.
- **Links must stay valid until the record is processed.** Records are
  processed in the background (section 3), and at busy times that can be
  hours or more after submission. Use the longest link expiry you can (S3
  allows up to 7 days), and send records soon after signing their links. A
  record whose link has already expired cannot be imported; re-send it with a
  freshly signed link.
- URLs must be `http://` or `https://`.
- Recognised formats are JPEG, PNG, GIF, WebP and PDF.

<!-- REVIEW before sending: the next point is only true once the fix for
"Owned land_information entries must include a land certificate image" on re-sends is
deployed. Today, re-sending a farmer whose owned plots already have certificates fails. -->

- When a farmer is re-sent and the registry already holds the certificate for a
  `land_id`, the image is not downloaded again and the existing certificate is kept.

---

## 8. Responses and errors

### 8.1 Checked immediately (HTTP error, nothing stored)

| HTTP | When | Body |
|---|---|---|
| `401` | Missing or wrong API key | `{"detail": "Invalid or missing API key."}` |
| `422` | Request structure invalid: `records` empty or more than 10, `chunk_size` outside 1–10, wrong types; for the land endpoint, missing `record_id` / `farm_id` / `national_id` / `land_information`, or a land item without `land_id` | `{"detail": [ { "loc": [...], "msg": "...", "type": "..." } ]}` |
| `400` / `500` | The request could not be stored (server-side problem) | `{"detail": "..."}`. Retry later. |

### 8.2 Success response (`200`)

```json
{
  "source": "mavuno",
  "batch_reference": "mavuno-batch-2026-10-23-001",
  "total_records": 2,
  "chunk_size": 10,
  "chunk_count": 1,
  "processed": 2,
  "succeeded": 0,
  "skipped": 0,
  "queued": 2,
  "failed": 0,
  "chunks": [
    {
      "chunk_index": 1,
      "requested": 2,
      "processed": 2,
      "succeeded": 0,
      "skipped": 0,
      "queued": 2,
      "failed": 0,
      "results": [
        {
          "index": 0,
          "record_id": "mavuno-ET-fff45d46fdd73a94-1",
          "status": "queued",
          "intake_id": 1712345,
          "reason": "Record stored and queued for background import."
        },
        {
          "index": 1,
          "record_id": "mavuno-ET-0d2ba874d11d29ba-1",
          "status": "queued",
          "intake_id": 1712346,
          "reason": "Record stored and queued for background import."
        }
      ]
    }
  ]
}
```

The response also contains some internal fields (for example `import_xmlid`,
`storage_table` and `image_actions_*`). Ignore them.

| Per-record `status` | Meaning |
|---|---|
| `queued` | Stored and waiting for background processing. This is the normal result. |
| `failed` | The record could not be stored; see `error`. Re-send it. |

**Keep each record's `intake_id`.** It identifies the exact submission when you
ask ATI about a record.

### 8.3 Outcomes after background processing

| Outcome | Meaning |
|---|---|
| success | The farmer (and household, land, crops, livestock) was written to the registry. |
| skipped | Matched an existing farmer that this integration must not modify, for example one registered through ATI's field app (ODK). |
| failed | A validation or processing error, such as a missing required field, unknown location, invalid ID format, unknown crop code or image download failure. Fix the data and re-send. |

Records that hit a temporary problem (a network timeout, for example) are retried
automatically up to 3 times before being marked failed.

---

## 9. Re-sending records

- Re-sending a farmer **updates** the existing registration; it does not create
  a duplicate. The farmer is recognised by `farm_id` first, then by national ID
  (UID, RID, FAN).
- Re-send the **complete** record, not only the changed fields.
- Use the same `record_id` (`mavuno-<farm_id>`) every time.
- When re-sending to fix an expired image link, sign new links just before sending.
- Avoid sending the same record repeatedly within a short time; each copy is
  processed separately.

---

## 10. Helper endpoints

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /mavuno/health` | No | Service availability check. |
| `GET /mavuno/imports/template` | Yes | Returns a full example batch payload with all supported fields (`batch_request_template`, `record_payload_template`, `farmer_template`, `additional_farmer_template`). |

---

## 11. Known limitations

- The final outcome of a queued record (success, skipped or failed) cannot yet be
  queried through the API.
- `demographics.birthdate` must be Gregorian; an Ethiopian-calendar birthdate
  field is not supported for farmers. (`other_household_members[].birthdate`
  is the exception: it is Ethiopian calendar.)
- Lists of genders, income sources, crops, livestock types and locations come from
  the registry's reference data and can grow over time. Values not in the
  registry are rejected.
