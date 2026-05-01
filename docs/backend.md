# Na 3D Slicer Service — Backend

## Python stack

| Layer | Choice | Role |
| --- | --- | --- |
| HTTP API | **FastAPI** | REST endpoints, request validation, automatic OpenAPI docs, async-friendly app structure. |
| Slicing orchestration | Existing **`slicer/`** package | Config loading, STL discovery, Orca command construction, batch execution, metadata and thumbnails. |
| Job execution | Background tasks or Celery (see `architecture.md`) | Decouple HTTP latency from slice duration. |
| Persistence | SQLAlchemy + SQLite/Postgres (or JSON store for MVP) | Job records and query by `task_id` (see `database.md`). |

## Integration with existing `slicer/` modules

The repository already provides building blocks:

- **`slicer.config`** — Load and validate YAML/JSON batch configuration (`BatchSliceConfig`, `load_config_file`).
- **`slicer.processor`** — Build Orca CLI commands and run one STL through slicing, previews, and `metadata.json` (`build_slice_command`, `process_one_stl`).
- **`slicer.runner`** — Directory STL discovery, preset path preparation, and sequential batch orchestration (`run_batch`, `list_stl_files`, `prepare_load_settings_paths`).
- **`slicer.metadata`** — Parse G-code into **`metadata.json`**-style records (estimated time, filament usage, dimensions).
- **`slicer.thumbnails`** — Generate preview assets where configured.
- **`slicer.logging_setup`** — Centralized logging configuration.

The FastAPI layer should:

1. Map **uploaded files + profile/preset selections** into a **`BatchSliceConfig`** (or a slice-specific subset) for a **single job** or small batch.
2. Invoke the same **command-building and runner** paths the CLI uses, so behavior matches **`batch_slice.py`**.
3. On success, read **`metadata.json`** and thumbnail paths from the job output directory and attach them to the job record for **`GET /v1/tasks/{id}`**.

## File storage strategy

### Temporary / inbound storage

- **Uploaded STLs** and ad-hoc config snippets land in a **writable inbound area** (e.g. `files/inputs/{task_id}/` or a temp prefix).
- Files should be **virus-scanned or size-limited** at the API boundary (policy TBD); at minimum, enforce **max upload size** and **`.stl` content checks**.
- Inbound files may be **deleted after success** or retained according to retention policy; the documented contract is that **outputs** are the durable artifact for download.

### Organized / outbound storage

- **Per-job output directories** under e.g. `files/outputs/{task_id}/` or `files/outputs/{sanitized_stem}/` mirror the current batch layout.
- Each folder should contain at least:
  - **`.gcode`** (or configured suffix)
  - **`metadata.json`** (from `slicer.metadata`)
  - Optional **thumbnails** / previews
- The API returns **signed or opaque download URLs** that stream a **ZIP** of that folder (`GET /v1/download/{id}`).

### Configuration and presets

The Docker image already copies **`files/presets/`** and uses **`config.docker.yaml`**. The API should allow:

- Referencing **named presets** shipped in the image, and/or
- Uploading **small override fragments** merged into the base config (exact merge rules to be defined in implementation).

## Operational notes

- **Single working directory** (`BATCH_SLICE_ROOT` / `/app` in Docker) keeps paths stable across environments.
- **Structured logging** (see `rules.md`) is required for correlating `task_id` with Orca subprocess logs.
- **Resource limits** (CPU, memory, concurrent slices) should be enforced at the worker or process pool level to protect shared servers.
