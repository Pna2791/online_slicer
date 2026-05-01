# Na 3D Slicer Service — API Contract

**Style:** OpenAPI 3 / REST. FastAPI will expose **`/openapi.json`** and **`/docs`** (Swagger UI) when implemented.

**Base path:** `/v1`  
**Content types:** `multipart/form-data` for uploads; `application/json` for JSON bodies and responses unless noted.

---

## `POST /v1/slice`

**Summary:** Submit one STL and slicing configuration; enqueue a background job.

### Request

- **Method / path:** `POST /v1/slice`
- **Headers:** `Accept: application/json`
- **Body:** `multipart/form-data`

| Field | Type | Required | Description |
| --- | --- | --- | --- |
| `file` | file | Yes | STL binary (`.stl`). |
| `config` | string (JSON) | Optional | Inline JSON overriding or extending server defaults (preset name, layer height, etc.). |
| `preset` | string | Optional | Name of a server-known preset under `files/presets/` (exact semantics TBD). |

### Response — `202 Accepted`

Returned immediately after the job is accepted and queued.

```json
{
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "pending",
  "message": "Slice job queued"
}
```

### Error responses

| HTTP | Condition |
| --- | --- |
| `400` | Missing file, wrong extension, empty file, or invalid JSON in `config`. |
| `413` | Upload exceeds configured maximum size. |
| `503` | Server cannot accept jobs (queue full / maintenance). |

---

## `GET /v1/tasks/{id}`

**Summary:** Poll slice job status and retrieve metadata when available.

### Request

- **Method / path:** `GET /v1/tasks/{id}`
- **Path parameter:** `id` — same as `task_id` from `POST /v1/slice`.

### Response — `200 OK`

```json
{
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "running",
  "filename": "Bracket.stl",
  "metadata": null,
  "created_at": "2026-05-01T10:00:00Z",
  "completed_at": null,
  "error_message": null,
  "previews": {
    "thumbnails": []
  }
}
```

When finished successfully, `metadata` is populated per `database.md`, and `previews` may list URLs or relative paths for images.

Terminal example:

```json
{
  "task_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "succeeded",
  "filename": "Bracket.stl",
  "metadata": {
    "estimated_print_time": "1h 20m",
    "filament_used_mm": 2100.0,
    "filament_used_g": 6.4,
    "model_dimensions": { "x_mm": 120, "y_mm": 60, "z_mm": 25 }
  },
  "created_at": "2026-05-01T10:00:00Z",
  "completed_at": "2026-05-01T10:04:12Z",
  "error_message": null,
  "previews": {
    "thumbnails": ["/v1/tasks/550e8400-e29b-41d4-a716-446655440000/preview/0.png"]
  }
}
```

### Error responses

| HTTP | Condition |
| --- | --- |
| `404` | Unknown `task_id`. |

---

## `GET /v1/download/{id}`

**Summary:** Download a **ZIP** archive of the job’s output folder (G-code, `metadata.json`, thumbnails).

### Request

- **Method / path:** `GET /v1/download/{id}`
- **Path parameter:** `id` — `task_id`.

### Response — `200 OK`

- **Headers:** `Content-Type: application/zip`, `Content-Disposition: attachment; filename="<task_id>.zip"`
- **Body:** Raw ZIP bytes.

### Error responses

| HTTP | Condition |
| --- | --- |
| `404` | Unknown task or no package yet. |
| `409` | Job not in `succeeded` state (still running or failed). |

---

## Health and documentation (implementation extras)

| Endpoint | Purpose |
| --- | --- |
| `GET /health` | Liveness: process up. |
| `GET /ready` | Readiness: DB reachable, disk writable, worker accepting jobs (optional). |
| `GET /openapi.json` | Machine-readable contract. |

These are **recommended** but not strictly part of the minimal `/v1` surface.
