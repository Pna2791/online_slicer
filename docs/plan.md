# Na 3D Slicer Service — Roadmap

## Phase 1 — Wrap existing logic in FastAPI (MVP)

**Goal:** Expose the current **Docker + Xvfb + OrcaSlicer** batch pipeline over HTTP with minimal new moving parts.

Deliverables:

- FastAPI app with **`POST /v1/slice`**, **`GET /v1/tasks/{id}`**, **`GET /v1/download/{id}`** (see `api.md`).
- **Background execution** via FastAPI **BackgroundTasks** (or equivalent single-process queue).
- Reuse **`slicer/`** modules and the same **config/presets** layout as `batch_slice.py`.
- **In-memory or filesystem-only** job tracking acceptable for the first cut if it unblocks integration testing.
- **Structured logging** and basic **upload size** limits.

Exit criteria: a client can upload an STL, poll until `succeeded`, and download a ZIP of outputs inside the existing container model.

---

## Phase 2 — Database integration and task history

**Goal:** Durable jobs, restart-safe state, and operator visibility.

Deliverables:

- **SQLAlchemy** persistence matching `database.md` (SQLite first, Postgres optional).
- **Alembic** migrations once the schema is stable.
- **History listing** endpoint (e.g. `GET /v1/tasks?limit=&cursor=`) for staff dashboards.
- Optional transition to **Celery + Redis** if concurrency and retries outgrow BackgroundTasks.
- Retention policy for inbound/outbound files (TTL or manual admin).

Exit criteria: API restarts do not lose job state; users can browse recent jobs and re-download completed ZIPs.

---

## Phase 3 — Web dashboard and authentication

**Goal:** First-class **web UI** and controlled access for **Xưởng in Na** users.

Deliverables:

- Frontend per `frontend.md`: **drag-and-drop**, **polling UI**, **previews**, **downloads**.
- **Authentication** (session login, API keys, or SSO — product decision).
- **Role separation** if needed (e.g. operator vs admin: config upload, queue pause).
- Hardening: **rate limits**, **CORS** policy, **HTTPS** termination at reverse proxy.

Exit criteria: non-technical users can run slices end-to-end in the browser; access is not anonymously open unless explicitly chosen for internal networks.
