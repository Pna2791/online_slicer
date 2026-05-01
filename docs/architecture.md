# Na 3D Slicer Service — Architecture

## High-level system design

The service follows a **client–server** model:

```mermaid
flowchart LR
  subgraph clients
    Web[Web browser]
    API_Client[API clients / scripts]
  end
  subgraph server["Na 3D Slicer Service"]
    API[REST API]
    Jobs[Job queue / workers]
    FS[(File storage)]
  end
  subgraph worker_env["Worker container(s)"]
    Xvfb[Xvfb DISPLAY :99]
    Orca[OrcaSlicer CLI]
  end
  Web --> API
  API_Client --> API
  API --> Jobs
  Jobs --> FS
  Jobs --> Xvfb
  Xvfb --> Orca
  Orca --> FS
```

- **Clients** upload STLs and slice parameters; they poll for status and download zipped results.
- **Server** accepts requests, persists job state, schedules work, and serves files.
- **Workers** execute slicing inside the same **Docker** image philosophy as today: **virtual framebuffer** for GL, **OrcaSlicer** as the engine.

## Dockerized environment and headless GL

The current production-style image (see repository `Dockerfile`) establishes:

- **Ubuntu** base with **Xvfb**, Mesa/GL, and GTK/WebKit-style dependencies required by OrcaSlicer.
- **OrcaSlicer** delivered as a downloaded AppImage, **extracted** with `--appimage-extract` (no FUSE mount at runtime).
- **`entrypoint.sh`** starts **Xvfb** on **`:99`**, sets **`DISPLAY=:99`**, then runs the application command.
- **`ORCA_PATH`** points at the extracted `AppRun` binary.

The web service **must preserve** this pattern: any API or worker process that invokes Orca should run under the same entrypoint so OpenGL and UI toolkit initialization succeed in batch mode.

## Async task processing

Slicing is **long-running and CPU-heavy**. The API should **return quickly** with a **task identifier** and process work **asynchronously**.

Recommended directions (choose one for implementation):

| Approach | When to use |
| --- | --- |
| **FastAPI `BackgroundTasks`** | MVP, single-node deployment, low concurrency; simplest wiring. |
| **Celery + Redis** | Multiple workers, retries, visibility timeouts, horizontal scaling. |

Regardless of mechanism, semantics stay the same: **enqueue on `POST`**, **transition job state** (`pending` → `running` → `succeeded` / `failed`), **persist logs and artifact paths**.

## Folder-based output encapsulation

Aligned with the existing layout (`files/inputs`, `files/outputs`):

- Each slice job should resolve to a **dedicated output directory** (e.g. per STL basename or per `task_id` subfolder).
- Artifacts typically include **G-code**, **`metadata.json`** (print time, filament, dimensions), and **thumbnail/preview** assets where enabled.
- Downloads expose a **ZIP** of that folder for a stable contract to the frontend and external tools.

This encapsulation is the **integration boundary** between the slicer engine and the API layer: the API tracks **paths and checksums**, not raw Orca internals.

## Non-goals (at architecture level)

- Replacing OrcaSlicer with another engine (out of scope for this document).
- Running the GUI interactively inside the container (headless batch only).
