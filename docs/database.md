# Na 3D Slicer Service — Database

## Goals

Persist **slice jobs** with enough information to support **polling**, **history**, and **download** without scanning the filesystem on every request. Keep the first implementation **lightweight** and easy to run in Docker.

## Recommended approach

| Phase | Storage | Notes |
| --- | --- | --- |
| MVP | **SQLAlchemy** + **SQLite** (single file under `/app/data` or a mounted volume) | Zero extra infrastructure; easy backup via file copy. |
| Production | **PostgreSQL** | Better concurrency and durability for multiple API instances. |
| Alternative MVP | **TinyDB** or **JSON files** per job | Very simple but weaker querying and concurrency; acceptable only for strict single-process deployments. |

## Schema: `jobs` table

Logical model (SQL-style names; map to SQLAlchemy models in code):

| Column | Type | Constraints | Description |
| --- | --- | --- | --- |
| `id` | UUID or bigserial | PK | Internal row id (optional if `task_id` is the only key). |
| `task_id` | string | UNIQUE, NOT NULL | Public identifier returned by `POST /v1/slice` (e.g. UUID string). |
| `status` | string | NOT NULL | `pending`, `running`, `succeeded`, `failed`, `cancelled`. |
| `filename` | string | NOT NULL | Original STL basename or primary input name. |
| `metadata` | JSON | NULLABLE | Parsed result: e.g. `estimated_print_time`, `filament_used_mm`, `filament_used_g`, `model_dimensions`, `file_size_bytes`, etc. (align with `slicer.metadata.JobMetadata`). |
| `error_message` | text | NULLABLE | User-safe message when `status = failed`. |
| `output_path` | string | NULLABLE | Base directory or ZIP path for artifacts (server-internal). |
| `created_at` | timestamptz | NOT NULL | Job creation time (UTC). |
| `completed_at` | timestamptz | NULLABLE | When terminal state reached (`succeeded` or `failed`). |

## Indexing

- **Unique index** on `task_id` for **`GET /v1/tasks/{id}`**.
- **Index** on `created_at DESC` for **history** and admin views.

## Metadata JSON shape

The `metadata` column should store the same structure (or a superset) as the existing **`metadata.json`** produced by **`slicer.metadata`**, for example:

```json
{
  "filename": "part.stl",
  "timestamp": "2026-05-01T12:00:00+00:00",
  "filament_used_mm": 1234.5,
  "filament_used_g": 9.8,
  "estimated_print_time": "2h 15m 30s",
  "model_dimensions": { "x_mm": 100, "y_mm": 80, "z_mm": 40 },
  "file_size_bytes": 4567890
}
```

Exact keys may evolve; treat this column as **versioned JSON** and avoid breaking clients by adding fields rather than renaming.

## Migration strategy

- Use **Alembic** (with SQLAlchemy) when the schema stabilizes.
- For early MVP, **create_all** on startup is acceptable if the team accepts manual migration later.
