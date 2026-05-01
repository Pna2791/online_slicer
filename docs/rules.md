# Na 3D Slicer Service — Coding Standards

## Python

### Type hints

- **All public functions and methods** must have **type annotations** for parameters and return values (`def foo(x: int) -> str:`).
- Use **`from __future__ import annotations`** where forward references help readability.
- Prefer **`pathlib.Path`** over string paths for filesystem work.

### Logging

- Use the **`logging`** module; **do not** use bare **`print`** in production code paths (tests and CLI-only utilities may use `print` when user-facing output is intentional, e.g. dry-run listings in `batch_slice.py`).
- Configure logging via **`slicer.logging_setup`** (or a shared FastAPI logging config) so log level and format are consistent.
- Include **`task_id`** in log messages inside the API/worker layer for traceability.

### Errors and validation

- **Corrupted or invalid STL uploads:** validate early (magic bytes / parser sanity) and return **`400`** with a clear message; do not let Orca fail with opaque errors when avoidable.
- Map subprocess failures from Orca to **structured logs** and a **safe `error_message`** on the job record (no stack traces to clients).
- Use **domain-specific exceptions** internally; translate to **HTTPException** at the API boundary.

### Async and blocking work

- **Do not** block the event loop with long Orca runs: run subprocesses in a **thread pool** or **dedicated worker process** (Celery) depending on architecture choice.

## Docker and portability

- **Top priority:** the service must run in the same **headless** model as today: **`entrypoint.sh` → Xvfb → app**, **`DISPLAY=:99`**, **`ORCA_PATH`** for extracted OrcaSlicer.
- Avoid dependencies that require **FUSE** or interactive displays at runtime.
- Keep **`WORKDIR`** and env vars (`BATCH_SLICE_ROOT`, input/output roots) **configurable** via environment for different deployments.
- Document **volume mounts** for persistent `files/outputs` and database files in deployment notes (separate from this file if needed).

## API and contracts

- **OpenAPI-first:** FastAPI models should match **`docs/api.md`**; when the contract changes, update **this doc** in the same change set.
- **Stable `task_id`:** opaque string (UUID recommended); never recycle IDs.

## Testing

- Add **unit tests** for config merging, metadata parsing, and API validation.
- Add at least one **integration test** that runs in CI with **Orca stubbed or optional** if full Orca is too heavy for CI (document the strategy when introduced).

## Security

- Enforce **maximum upload size** and **content type** checks on STL uploads.
- Never expose raw **server filesystem paths** in JSON responses; use **`task_id`** and controlled download routes.
