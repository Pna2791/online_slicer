# Na 3D Slicer Service — Product

## Problem statement

Batch slicing for 3D printing remains **manual and slow**: operators must open desktop slicers, apply profiles, run jobs one file at a time, and track outputs across scattered folders. For **workshop-scale** throughput (many STLs, repeat jobs, shared presets), this does not scale and introduces inconsistent naming, lost metadata, and long turnaround.

## Solution

**Na 3D Slicer Service** provides **automated, API-driven slicing** on top of the existing **Dockerized, headless OrcaSlicer** pipeline. Jobs are submitted programmatically (and later via a web UI); the system runs Orca under **Xvfb** for headless OpenGL, produces **G-code** and **structured metadata** (print time, filament usage, dimensions), and stores each job in a **self-contained output folder** (G-code, thumbnails, `metadata.json`).

## Target users

- **Xưởng in Na** — workshop staff running production batches and needing repeatable slices from shared presets.
- **Internal Na customers** — teams or partners who need slices without installing OrcaSlicer locally.
- **Operators and integrators** — anyone wiring slicing into upstream CAD/planning tools via HTTP.

## Key value propositions

| Value | Description |
| --- | --- |
| **Instant preview** | Thumbnails and 3D-oriented previews derived from the pipeline give quick visual confirmation before download or print farm handoff. |
| **Automated G-code metadata** | Parsed from G-code (and related outputs) into machine-readable fields: estimated time, filament length/mass, model bounds, timestamps. |
| **Encapsulated folders** | Each logical job maps to a dedicated directory (inputs isolated from outputs; one folder per slice result for zip/export and audit trails). |
| **Headless, portable runs** | Same **Docker** image used locally or on a server: **Xvfb** + extracted OrcaSlicer AppImage (no FUSE), predictable `DISPLAY=:99`. |

## Relationship to the current codebase

Today the repository implements a **CLI batch slicer** (`batch_slice.py`) and **`slicer/`** modules (config, Orca runner, metadata extraction, thumbnails). The web service will **wrap and extend** this behavior without replacing the core slicing engine.
