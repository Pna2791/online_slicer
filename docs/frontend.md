# Na 3D Slicer Service — Frontend

## Purpose

Provide a **small, focused web interface** for operators who prefer a browser over raw API calls. The UI is a thin layer over the same **REST contract** documented in `api.md`.

## Core features

### Drag-and-drop STL upload

- Accept **one or more `.stl`** files (and optional profile selection).
- Show **file name, size, and basic validation** before submit.
- On submit, call **`POST /v1/slice`** and store the returned **`task_id`**.

### Real-time status tracking

- Poll **`GET /v1/tasks/{id}`** on an interval (e.g. every 1–2 seconds while `status` is `pending` or `running`).
- Display a clear **state machine**: queued → slicing → packaging → done / error.
- Surface **error messages** from the API when `status` is `failed` (e.g. corrupt STL, Orca failure).

### 3D / image preview gallery

- When the task completes, render **thumbnail images** returned in the task payload (URLs or base64 per API design).
- Optionally embed a **lightweight 3D viewer** for the uploaded STL (client-side only) for pre-slice sanity checks; post-slice preview may rely on **generated thumbnails** rather than re-parsing G-code in the browser.

### Download links

- Offer a primary action: **Download ZIP** via **`GET /v1/download/{id}`** when the job succeeded.
- Show **metadata summary** inline: estimated print time, filament usage, model dimensions (from `metadata` on the task resource).

## UX principles

- **Minimal steps**: upload → slice → download.
- **Honest progress**: indeterminate progress when the backend does not expose percent-complete; otherwise show a bar if added later.
- **Mobile-friendly layout** optional; desktop-first is acceptable for workshop use.

## Tech stack (suggested, not mandatory)

- **React** or **Vue** SPA, or **server-rendered** pages if the team prefers simplicity.
- Use the **OpenAPI** document produced by FastAPI (`/openapi.json`) to generate a typed client or fetch wrappers.

## Authentication (later)

Phase 3 may require **login** or **API tokens** for the UI. Until then, the frontend can target the same base URL as internal users; see `plan.md`.
