"""
FastAPI entry point for the Na 3D slicer service (async job enqueue + status + assets).
"""

from __future__ import annotations

import dataclasses
import io
import json
import logging
import os
import uuid
import zipfile
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from slicer.config import (
    BatchSliceConfig,
    ConfigError,
    OutputManagementConfig,
    load_config_file,
)
from slicer.logging_setup import setup_logging
from slicer.processor import process_one_stl
from slicer.runner import prepare_load_settings_paths

log = logging.getLogger(__name__)

_PREVIEW_RETRY_AFTER_SEC = "2"
_PREVIEW_CACHE_MAX = 32
_preview_bytes_cache: OrderedDict[str, tuple[int, bytes, str, str]] = OrderedDict()
"""job_id -> (mtime_ns, body, media_type, filename) for recent preview GETs."""


def _preview_processing_response() -> JSONResponse:
    return JSONResponse(
        status_code=202,
        content={"status": "processing", "message": "Image is still rendering"},
        headers={"Retry-After": _PREVIEW_RETRY_AFTER_SEC},
    )


def _media_type_for_preview_image(img: Path) -> str:
    if img.suffix.lower() in {".jpg", ".jpeg"}:
        return "image/jpeg"
    return "image/png"


def _preview_from_cache(jid: str, img: Path) -> Response | None:
    try:
        st = img.stat()
    except OSError:
        return None
    ent = _preview_bytes_cache.get(jid)
    if not ent or ent[0] != st.st_mtime_ns:
        return None
    _preview_bytes_cache.move_to_end(jid)
    _mtime_ns, body, media, filename = ent
    return Response(
        content=body,
        media_type=media,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


def _store_preview_in_cache(jid: str, img: Path, body: bytes, media: str) -> Response:
    try:
        mtime_ns = img.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    filename = img.name
    _preview_bytes_cache[jid] = (mtime_ns, body, media, filename)
    _preview_bytes_cache.move_to_end(jid)
    while len(_preview_bytes_cache) > _PREVIEW_CACHE_MAX:
        _preview_bytes_cache.popitem(last=False)
    return Response(
        content=body,
        media_type=media,
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


def batch_slice_root() -> Path:
    raw = os.environ.get("BATCH_SLICE_ROOT", "").strip()
    if raw:
        return Path(os.path.expandvars(os.path.expanduser(raw))).resolve()
    return Path(__file__).resolve().parent


def resolve_config_path(root: Path) -> Path:
    env = os.environ.get("SLICER_CONFIG", "").strip()
    if env:
        p = Path(os.path.expandvars(os.path.expanduser(env)))
        if p.is_absolute():
            return p.resolve()
        return (root / p).resolve()
    return (root / "config.docker.yaml").resolve()


def load_base_config() -> BatchSliceConfig:
    root = batch_slice_root()
    path = resolve_config_path(root)
    return load_config_file(path)


def config_for_job(base: BatchSliceConfig, root: Path, job_id: str) -> BatchSliceConfig:
    job_input = (root / "files" / "inputs" / "jobs" / job_id).resolve()
    job_output = (root / "files" / "outputs" / "jobs" / job_id).resolve()
    om = OutputManagementConfig(use_subfolders=False, clear_existing=True)
    return dataclasses.replace(
        base,
        input_dir=job_input,
        output_dir=job_output,
        output_management=om,
    )


def job_input_dir(root: Path, job_id: str) -> Path:
    return (root / "files" / "inputs" / "jobs" / job_id).resolve()


def job_output_dir(root: Path, job_id: str) -> Path:
    return (root / "files" / "outputs" / "jobs" / job_id).resolve()


def parse_job_id(job_id: str) -> str:
    try:
        return str(uuid.UUID(job_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="job_id must be a UUID") from exc


def write_failed_marker(output_dir: Path, message: str) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    payload = {"error": message}
    (output_dir / "failed.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def run_slice_background(job_id: str) -> None:
    """Runs after HTTP response; must not raise uncaught exceptions."""
    root = batch_slice_root()
    out_dir = job_output_dir(root, job_id)
    in_dir = job_input_dir(root, job_id)
    log.info("Job %s: background slice started (input=%s output=%s)", job_id, in_dir, out_dir)
    try:
        base = load_base_config()
        cfg = config_for_job(base, root, job_id)
        cfg.load_settings_paths = prepare_load_settings_paths(cfg)
        cfg.validate()
    except ConfigError as exc:
        log.error("Job %s: invalid configuration: %s", job_id, exc)
        write_failed_marker(out_dir, f"Configuration error: {exc}")
        return
    except Exception as exc:  # noqa: BLE001
        log.exception("Job %s: failed while preparing configuration", job_id)
        write_failed_marker(out_dir, str(exc))
        return

    try:
        stls = sorted(p for p in in_dir.iterdir() if p.is_file() and p.suffix.lower() == ".stl")
        if not stls:
            log.error("Job %s: no STL in %s", job_id, in_dir)
            write_failed_marker(out_dir, "No STL found for this job")
            return
        stl_path = stls[0]
        if len(stls) > 1:
            log.warning("Job %s: multiple STLs in job folder; using %s", job_id, stl_path.name)

        outcome = process_one_stl(cfg, stl_path)
        if not outcome.success:
            log.error("Job %s: slice outcome failure: %s", job_id, outcome.message)
            write_failed_marker(out_dir, outcome.message or "Slicing failed")
    except Exception as exc:  # noqa: BLE001
        log.exception("Job %s: unexpected error during slicing", job_id)
        try:
            write_failed_marker(out_dir, str(exc))
        except OSError:
            log.exception("Job %s: could not write failed.json", job_id)


@asynccontextmanager
async def lifespan(app: FastAPI):
    root = batch_slice_root()
    cfg_path = resolve_config_path(root)
    try:
        setup_logging("INFO", root / "api.log")
    except OSError:
        setup_logging("INFO", None)
    try:
        load_base_config()
        log.info("Slicer API startup OK (root=%s config=%s)", root, cfg_path)
    except ConfigError as exc:
        log.error("Slicer API startup: configuration invalid: %s", exc)
    yield
    log.info("Slicer API shutdown")


app = FastAPI(
    title="Na 3D Slicer API",
    version="1.0.0",
    lifespan=lifespan,
)


class SliceEnqueueResponse(BaseModel):
    job_id: str = Field(..., description="Opaque job identifier (UUID).")
    output_path: str = Field(
        ...,
        description="Job output directory relative to BATCH_SLICE_ROOT.",
    )


class HealthResponse(BaseModel):
    status: str = Field(default="ok", description="Process is accepting HTTP requests.")


@app.get("/health", response_model=HealthResponse, tags=["ops"])
@app.get("/v1/health", response_model=HealthResponse, tags=["v1"])
async def health() -> HealthResponse:
    return HealthResponse()


class JobStatusResponse(BaseModel):
    job_id: str
    status: str = Field(..., description='One of: "processing", "completed", "failed".')
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="Present when status is completed (contents of metadata.json).",
    )
    error: str | None = Field(
        default=None,
        description="Present when status is failed.",
    )


@app.post("/v1/slice", response_model=SliceEnqueueResponse, tags=["v1"])
@app.post(
    "/api/slicer",
    response_model=SliceEnqueueResponse,
    tags=["v1"],
    summary="Enqueue slice job (UI path; same as POST /v1/slice)",
)
async def enqueue_slice(
    background_tasks: BackgroundTasks,
    file: UploadFile,
) -> SliceEnqueueResponse:
    if not file.filename or not file.filename.lower().endswith(".stl"):
        raise HTTPException(status_code=400, detail="Expected an STL file upload (.stl extension).")

    job_id = str(uuid.uuid4())
    root = batch_slice_root()
    in_dir = job_input_dir(root, job_id)
    out_dir = job_output_dir(root, job_id)
    in_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    safe_name = Path(file.filename).name
    dest = in_dir / safe_name
    log.info("Job %s: accepting upload %s -> %s", job_id, file.filename, dest)

    try:
        data = await file.read()
        dest.write_bytes(data)
    except OSError as exc:
        log.error("Job %s: failed to save upload: %s", job_id, exc)
        raise HTTPException(status_code=500, detail="Could not save uploaded file.") from exc

    rel_output = os.path.relpath(out_dir, root)
    if rel_output.startswith(".."):
        rel_output = str(Path("files") / "outputs" / "jobs" / job_id)

    background_tasks.add_task(run_slice_background, job_id)
    log.info("Job %s: queued background slice; output_path=%s", job_id, rel_output)
    return SliceEnqueueResponse(job_id=job_id, output_path=rel_output.replace(os.sep, "/"))


@app.get("/v1/status/{job_id}", response_model=JobStatusResponse, tags=["v1"])
@app.get(
    "/api/slicer/status/{job_id}",
    response_model=JobStatusResponse,
    tags=["v1"],
    summary="Job status (UI path; same as GET /v1/status/{job_id})",
)
async def job_status(job_id: str) -> JobStatusResponse:
    jid = parse_job_id(job_id)
    root = batch_slice_root()
    out_dir = job_output_dir(root, jid)
    in_dir = job_input_dir(root, jid)

    if not out_dir.is_dir() and not in_dir.is_dir():
        raise HTTPException(status_code=404, detail="Unknown job_id.")

    failed_path = out_dir / "failed.json"
    meta_path = out_dir / "metadata.json"

    if failed_path.is_file():
        try:
            err = json.loads(failed_path.read_text(encoding="utf-8")).get("error", "Job failed")
        except (json.JSONDecodeError, OSError):
            err = "Job failed"
        return JobStatusResponse(job_id=jid, status="failed", metadata=None, error=str(err))

    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            raise HTTPException(status_code=500, detail="metadata.json is unreadable.") from exc
        return JobStatusResponse(job_id=jid, status="completed", metadata=meta, error=None)

    return JobStatusResponse(job_id=jid, status="processing", metadata=None, error=None)


_PREVIEW_ROUTE_OPENAPI = {
    200: {"description": "Preview image bytes (PNG or JPEG)."},
    202: {
        "description": "Job exists but the preview file is not ready yet.",
        "content": {
            "application/json": {
                "example": {"status": "processing", "message": "Image is still rendering"}
            }
        },
    },
}


def _find_preview_image(out_dir: Path) -> Path | None:
    patterns = ("*.png", "*.jpg", "*.jpeg", "*.PNG", "*.JPG", "*.JPEG")
    found: list[Path] = []
    for pat in patterns:
        found.extend(out_dir.glob(pat))
    if not found:
        return None
    return sorted(found)[0]


@app.get(
    "/v1/preview/{job_id}",
    tags=["v1"],
    response_model=None,
    responses=_PREVIEW_ROUTE_OPENAPI,
)
@app.get(
    "/api/slicer/preview/{job_id}",
    tags=["v1"],
    response_model=None,
    responses=_PREVIEW_ROUTE_OPENAPI,
    summary="Preview image (UI path; same as GET /v1/preview/{job_id})",
)
async def job_preview(job_id: str, request: Request) -> FileResponse | JSONResponse | Response:
    jid = parse_job_id(job_id)
    root = batch_slice_root()
    out_dir = job_output_dir(root, jid)
    in_dir = job_input_dir(root, jid)

    if not in_dir.is_dir() and not out_dir.is_dir():
        raise HTTPException(status_code=404, detail="Unknown job_id.")

    failed_path = out_dir / "failed.json"
    if failed_path.is_file():
        raise HTTPException(status_code=404, detail="Preview not available (job failed).")

    meta_path = out_dir / "metadata.json"
    if not meta_path.is_file():
        return _preview_processing_response()

    img = _find_preview_image(out_dir)
    if not img or not img.is_file():
        return _preview_processing_response()

    media = _media_type_for_preview_image(img)
    if request.method == "HEAD":
        return FileResponse(img, media_type=media, filename=img.name)

    cached = _preview_from_cache(jid, img)
    if cached is not None:
        return cached

    try:
        body = img.read_bytes()
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Could not read preview image.") from exc
    return _store_preview_in_cache(jid, img, body, media)


@app.get("/v1/download/{job_id}", tags=["v1"])
@app.get(
    "/api/slicer/download/{job_id}",
    tags=["v1"],
    summary="Download job ZIP (UI path; same as GET /v1/download/{job_id})",
)
async def job_download(job_id: str) -> StreamingResponse:
    jid = parse_job_id(job_id)
    root = batch_slice_root()
    out_dir = job_output_dir(root, jid)
    meta_path = out_dir / "metadata.json"
    if not meta_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Download not available until the job is completed.",
        )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(out_dir.rglob("*")):
            if path.is_file():
                arc = path.relative_to(out_dir)
                zf.write(path, arcname=str(arc).replace(os.sep, "/"))
    body = buf.getvalue()
    headers = {"Content-Disposition": f'attachment; filename="{jid}.zip"'}
    return StreamingResponse(
        iter((body,)),
        media_type="application/zip",
        headers=headers,
    )
