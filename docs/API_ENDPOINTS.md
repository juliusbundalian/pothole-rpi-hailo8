# RoadWatch Production API Endpoints

This reference describes the candidate production API at commit
`dd58b368628758746a9d8b79dd051e84de3c6f03`. It contains 36 operations
across 21 API paths.

Production base URL:

```text
https://roadwatch-api-344731689328.us-central1.run.app
```

Interactive documentation is available at `/docs` and the generated OpenAPI
document at `/openapi.json`. The generated OpenAPI document currently has an
API-key scheme-name collision; see [Known contract issue](#known-contract-issue).

The 36-operation inventory below covers the application API. Framework and
static-serving routes are not Postman operations: `/docs`, `/redoc`,
`/openapi.json`, `/static/*`, and `/` (the bundled web frontend in the deployed
container). There is currently no dedicated `/health` endpoint.

## Authentication

| Name | Header | Intended caller | Never expose to |
|---|---|---|---|
| Device authentication | `X-Device-API-Key` | Raspberry Pi or another registered capture device | Browser JavaScript |
| Operator authentication | `X-Operator-API-Key` | Trusted backend, CLI, or Postman | Browser JavaScript |
| Public | None | Browser or other client | N/A |

The `pothole.watch` frontend should send operator operations through its trusted
backend. The operator key must not be bundled into the frontend.

## Endpoint index

| Resource | Method | Path | Auth | Success |
|---|---|---|---|---|
| Devices | `GET` | `/devices` | Public | `200` |
| Devices | `POST` | `/devices` | Operator | `201` |
| Devices | `PATCH` | `/devices/{device_id}` | Operator | `200` |
| Devices | `DELETE` | `/devices/{device_id}` | Operator | `200` |
| Detections | `GET` | `/detections` | Public | `200` |
| Detections | `POST` | `/detections` | Device | `201` new, `200` replay |
| Detections | `POST` | `/detections/batch` | Device | `201` |
| Detections | `GET` | `/detections/{id}` | Public | `200` |
| Detections | `PATCH` | `/detections/{id}` | Public | `200` |
| Detections | `DELETE` | `/detections/{id}` | Public | `200` |
| Detections | `PATCH` | `/detections/{id}/review` | Operator | `200` |
| Predictions | `GET` | `/predictions/{detection_id}` | Public | `200` |
| Predictions | `POST` | `/predictions/{detection_id}` | Operator | `202` |
| Predictions | `DELETE` | `/predictions/{detection_id}` | Operator | `200` |
| Recommendations | `GET` | `/recommendations/{detection_id}` | Public | `200` |
| Recommendations | `POST` | `/recommendations/{detection_id}/retry` | Operator | `202` |
| Reports | `GET` | `/reports/{detection_id}` | Public | `200` or redirect |
| Reports | `DELETE` | `/reports/{detection_id}` | Public | `200` |
| Legacy materials | `GET` | `/materials` | Public | `200` |
| Legacy materials | `POST` | `/materials` | Public | `201` |
| Legacy materials | `PATCH` | `/materials/{material_id}` | Public | `200` |
| Legacy materials | `DELETE` | `/materials/{material_id}` | Public | `200` |
| Price catalogs | `GET` | `/catalogs` | Public | `200` |
| Price catalogs | `POST` | `/catalogs` | Operator | `201` |
| Price catalogs | `GET` | `/catalogs/{catalog_id}` | Public | `200` |
| Price catalogs | `PATCH` | `/catalogs/{catalog_id}` | Operator | `200` |
| Price catalogs | `POST` | `/catalogs/{catalog_id}/activate` | Operator | `200` |
| Price catalogs | `PUT` | `/catalogs/{catalog_id}/materials/{material_code}` | Operator | `200` |
| Price catalogs | `DELETE` | `/catalogs/{catalog_id}/materials/{material_code}` | Operator | `200` |
| Price catalogs | `PUT` | `/catalogs/{catalog_id}/labor-rates/{repair_method}` | Operator | `200` |
| Price catalogs | `DELETE` | `/catalogs/{catalog_id}/labor-rates/{repair_method}` | Operator | `200` |
| Outcomes | `GET` | `/outcomes` | Operator | `200` |
| Outcomes | `POST` | `/outcomes/{detection_id}` | Operator | `201` |
| Outcomes | `GET` | `/outcomes/{outcome_id}` | Operator | `200` |
| Outcomes | `PATCH` | `/outcomes/{outcome_id}` | Operator | `200` |
| Outcomes | `POST` | `/outcomes/{outcome_id}/validate` | Operator | `200` |

## Devices

### `GET /devices`

Lists active registered devices. No authentication is currently required.

Response items contain `device_id`, `label`, and `registered_at`.

### `POST /devices`

Registers a device. Requires operator authentication.

```json
{
  "label": "vehicle-route-01"
}
```

Returns the new `device_id` and plaintext `api_key`. The plaintext key is shown
only once and must be stored securely on the RPi.

### `PATCH /devices/{device_id}`

Updates the device label. Requires operator authentication.

```json
{
  "label": "vehicle-route-01-updated"
}
```

### `DELETE /devices/{device_id}`

Soft-deletes a device while preserving its detection history. Requires operator
authentication. Returns `{"deleted": true}`.

## Detections

### `GET /detections`

Lists detections newest first. No authentication is currently required.

Optional query parameters:

| Parameter | Rules |
|---|---|
| `device_id` | Exact device ID |
| `severity` | `minor`, `moderate`, or `severe` |
| `status` | Exact legacy status string |
| `limit` | `1` to `100`; default `20` |
| `offset` | `0` or greater; default `0` |

### `POST /detections`

Accepts one device-authenticated multipart detection. The image limit is 10 MB
and the entire request limit is 11 MB.

Required multipart fields:

```text
detected_at, lat, lng, accuracy_m, model_version, area_cm2, diameter_cm,
depth_cm, segmentation_confidence, image
```

Optional multipart fields:

```text
client_event_id, scene_id, antenna_lat, antenna_lng, gps_fix_age_ms,
gps_quality, satellite_count, hdop, heading_deg, pothole_offset_east_m,
pothole_offset_north_m, coordinates_corrected, max_depth_cm,
edge_severity_level, surface_type, surface_source, measurement_confidence,
calibration_version, depth_model_version, measurement_method, evidence_sha256
```

If `client_event_id` is supplied, `scene_id` and the lowercase 64-character
`evidence_sha256` digest must also be supplied.

Response behavior:

- `201` and `duplicate: false`: a new event was accepted.
- `200` and `duplicate: true`: an identical device-scoped event was replayed.
- `409`: the event ID already exists with different immutable content.
- `413`: request body is too large.

New detections with `surface_type` equal to `asphalt` or `concrete` queue
recommendation work. Unknown surfaces require operator review first.

### `POST /detections/batch`

Submits a JSON array for offline synchronization. Requires device
authentication. Each item requires:

```json
{
  "detected_at": "2026-08-30T01:00:00Z",
  "lat": 14.5995,
  "lng": 120.9842,
  "accuracy_m": 3.5,
  "model_version": "yolov8-seg-v1.0",
  "area_cm2": 450.5,
  "diameter_cm": 24.0,
  "depth_cm": 8.5,
  "segmentation_confidence": 0.89,
  "image_base64": "BASE64_JPEG_DATA"
}
```

Returns `{"processed": number}`. This legacy batch route does not implement the
single-event idempotency/provenance contract and sets the surface to `unknown`.

### `GET /detections/{id}`

Returns one detection, including optional `info`, legacy `prediction`, and
`report` relationships. No authentication is currently required.

New top-level fields include event identity, GNSS provenance, corrected
coordinates, surface metadata, evidence hash, and these lifecycle statuses:

```text
ingestion_status, measurement_status, recommendation_status, repair_status
```

### `PATCH /detections/{id}`

Updates the legacy detection record. No authentication is currently required.

```json
{
  "lat": 14.5996,
  "lng": 120.9843,
  "accuracy_m": 2.8,
  "model_version": "yolov8-seg-v1.1",
  "status": "reviewed",
  "info": {
    "area_cm2": 475.0,
    "diameter_cm": 25.0,
    "depth_cm": 8.8,
    "segmentation_confidence": 0.91
  }
}
```

All properties are optional. Changing measurement dimensions invalidates or
requeues recommendation work as appropriate.

### `DELETE /detections/{id}`

Soft-deletes the detection and related report/recommendation data. No
authentication is currently required. Returns `{"deleted": true}`.

### `PATCH /detections/{id}/review`

Records an operator-confirmed road surface, invalidates the current
recommendation, and queues new work. Requires operator authentication.

```json
{
  "surface_type": "asphalt",
  "reason": "Confirmed from the source image"
}
```

`surface_type` must be `asphalt` or `concrete`; `reason` is required and limited
to 500 characters.

## Predictions and recommendations

### `GET /predictions/{detection_id}`

Returns a legacy-compatible view of the current recommendation, or a stored
legacy prediction. It returns `404` while neither exists. No authentication is
currently required.

Costs are nullable. The timestamp property is `predicted_at`, not
`generated_at`.

### `POST /predictions/{detection_id}`

Compatibility route that queues asynchronous recommendation work. Requires
operator authentication and returns `202`:

```json
{
  "detected_pothole_id": "uuid",
  "state": "pending",
  "attempt_count": 0,
  "next_attempt_at": "2026-08-30T01:00:00Z",
  "last_error": null
}
```

This route does not return a completed prediction.

### `DELETE /predictions/{detection_id}`

Soft-deletes the current recommendation or legacy prediction. Requires operator
authentication. Returns `{"deleted": true}`.

### `GET /recommendations/{detection_id}`

Returns recommendation history as an array. The current record is first,
followed by older versions in descending version order. No authentication is
currently required.

Important fields include `version`, `status`, `repair_method`, `confidence`,
`alternative_scores`, `explanations`, model/rule/catalog versions, nullable
costs, `cost_status`, `failure_reason`, `is_current`, and `materials`.

Canonical repair methods:

```text
hot_mix_patching, cold_mix_patching, pavement_reblocking, scaling_repair
```

Money values in recommendation, catalog, and outcome responses are decimal
strings and may be `null` where the price catalog is incomplete.

### `POST /recommendations/{detection_id}/retry`

Explicitly queues a recommendation retry. Requires operator authentication and
returns the same `202` job shape as `POST /predictions/{detection_id}`.

## Reports

### `GET /reports/{detection_id}`

Query parameter `format` accepts `json` or `pdf` and defaults to `json`. JSON
returns report metadata. PDF redirects to the stored PDF URL.

Returns `404` with `repair recommendation is not ready` when asynchronous
recommendation processing has not completed. No authentication is currently
required.

### `DELETE /reports/{detection_id}`

Soft-deletes the report. No authentication is currently required. Returns
`{"deleted": true}`.

## Legacy materials

These endpoints manage the old global material table. They are not the
authoritative versioned price catalog used by new recommendations.

### `GET /materials`

Lists `{id, name, unit_cost, unit}` records. Public.

### `POST /materials`

Creates a legacy material. Public.

```json
{
  "name": "Asphalt mix",
  "unit_cost": 125.5,
  "unit": "kg"
}
```

### `PATCH /materials/{material_id}`

Updates any provided legacy material fields. Public.

```json
{
  "unit_cost": 130.0
}
```

### `DELETE /materials/{material_id}`

Hard-deletes an unreferenced legacy material. Public. Returns `409` when the
material is referenced by a prediction.

## Price catalogs

### `GET /catalogs`

Lists catalog summaries. Public. Supports `limit` from 1 to 100, default 50,
and `offset` from 0.

### `POST /catalogs`

Creates a draft catalog. Requires operator authentication.

```json
{
  "version": "NCR-2026-01",
  "currency": "PHP",
  "region": "NCR",
  "source": "DPWH schedule",
  "effective_date": "2026-08-30",
  "is_validated": false
}
```

### `GET /catalogs/{catalog_id}`

Returns the catalog with nested `material_prices` and `labor_rates`. Public.

### `PATCH /catalogs/{catalog_id}`

Updates a draft catalog. Requires operator authentication. Optional properties
are `currency`, `region`, `source`, `effective_date`, and `is_validated`.

Once a catalog has been activated, it is immutable; create a new version rather
than editing it.

### `PUT /catalogs/{catalog_id}/materials/{material_code}`

Upserts a draft catalog material price. Requires operator authentication.

```json
{
  "unit": "kg",
  "unit_price": "125.50"
}
```

Allowed units are `kg`, `liter`, and `m3`. Material codes must match
`^[a-z][a-z0-9_]{0,99}$`.

### `DELETE /catalogs/{catalog_id}/materials/{material_code}`

Soft-deletes a material price from a draft catalog. Requires operator
authentication.

### `PUT /catalogs/{catalog_id}/labor-rates/{repair_method}`

Upserts a labor rate in a draft catalog. Requires operator authentication.

```json
{
  "cost_per_m2": "750.00",
  "minimum_charge": "500.00",
  "is_validated": true
}
```

`repair_method` must be one of the four canonical repair methods.

### `DELETE /catalogs/{catalog_id}/labor-rates/{repair_method}`

Soft-deletes a labor rate from a draft catalog. Requires operator
authentication.

### `POST /catalogs/{catalog_id}/activate`

Activates a validated catalog for its region/currency pair and deactivates the
previous active catalog in that scope. Requires operator authentication. An
unvalidated catalog returns `409`.

## Repair outcomes

All outcome endpoints require operator authentication. Only one outcome can
exist per detection.

### `GET /outcomes`

Lists outcomes newest first. Supports `limit` from 1 to 100, default 50, and
`offset` from 0.

### `POST /outcomes/{detection_id}`

Creates the actual repair outcome.

```json
{
  "actual_method": "hot_mix_patching",
  "actual_materials": [
    {
      "material_code": "hot_mix_asphalt",
      "name": "Hot mix asphalt",
      "unit": "kg",
      "quantity": "25.0000",
      "unit_price": "125.50"
    }
  ],
  "actual_material_cost": "3137.50",
  "actual_labor_cost": "750.00",
  "completion_status": "completed",
  "follow_up_condition": "Stable after seven days",
  "rework_required": false
}
```

`completion_status` is `completed`, `partial`, or `failed`. Total cost is only
calculated when both material and labor costs are provided.

### `GET /outcomes/{outcome_id}`

Returns one outcome.

### `PATCH /outcomes/{outcome_id}`

Updates at least one outcome property. A nonblank `reason` is always required.
Sending no effective change returns `409`. Editing a validated outcome resets
its validation and training eligibility.

```json
{
  "reason": "Corrected from contractor invoice",
  "actual_labor_cost": "800.00"
}
```

### `POST /outcomes/{outcome_id}/validate`

Marks an outcome as validated and training-eligible. Validation is idempotent.

```json
{
  "reason": "Invoice and completion photos verified"
}
```

## Common errors

FastAPI errors generally use:

```json
{
  "detail": "Error description"
}
```

| Status | Meaning |
|---|---|
| `400` | Invalid input or mutation failure |
| `401` | Invalid/missing device or operator credential |
| `403` | A required device header may be missing before device validation |
| `404` | Resource missing or asynchronous result not ready |
| `409` | Idempotency conflict, duplicate record, immutable resource, or no effective change |
| `413` | Detection upload is too large |
| `422` | Request validation failure |
| `500` | Unexpected server or report-generation failure |

## Removed endpoints

The candidate API removes all legacy job-order operations:

```text
GET    /job-orders
GET    /job-orders/{job_order_id}
PATCH  /job-orders/{job_order_id}
DELETE /job-orders/{job_order_id}
POST   /job-orders/{job_order_id}/resend-sms
```

## Known contract issue

The runtime correctly uses separate device and operator headers, but the two
FastAPI `APIKeyHeader` instances currently share the default OpenAPI scheme
name. Generated `/openapi.json` therefore documents secured routes using a
single `X-Operator-API-Key` scheme, including detection ingestion, which
actually requires `X-Device-API-Key` at runtime.

The accompanying Postman collection encodes the runtime behavior correctly and
keeps the two credentials separate.
