"""OrcaSlicer slice execution for one STL (CLI batch and API jobs)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

from slicer.config import BatchSliceConfig, load_settings_path_string
from slicer.metadata import write_job_metadata
from slicer.thumbnails import (
    effective_preview_scan_bytes,
    export_preview_image_from_gcode,
    export_preview_image_from_stl_matplotlib,
    export_preview_image_from_stl_pyrender,
    export_preview_image_via_3mf,
    gcode_has_thumbnail,
    inject_prusa_thumbnails_from_preview_pil,
    maybe_apply_thumbnail_fallback,
)

log = logging.getLogger(__name__)


@dataclass
class SliceOutcome:
    """Result of processing a single STL through Orca + previews + metadata."""

    success: bool
    message: str | None = None


def _should_wrap_xvfb(cfg: BatchSliceConfig) -> bool:
    mode = cfg.use_xvfb.lower()
    if mode in ("never", "false", "0", "no", "off"):
        return False
    if mode in ("always", "true", "1", "yes", "on"):
        return shutil.which(cfg.xvfb_prefix[0]) is not None
    # auto
    if sys.platform.startswith("linux"):
        return shutil.which(cfg.xvfb_prefix[0]) is not None
    return False


def build_slice_command(cfg: BatchSliceConfig, stl_path: Path) -> list[str]:
    inner: list[str] = [
        str(cfg.orcaslicer_binary),
        "--slice",
        str(cfg.slice_plate),
        "--load-settings",
        load_settings_path_string(cfg.load_settings_paths),
        "--outputdir",
        str(cfg.output_dir),
        *cfg.slice_extra_cli_args,
        str(stl_path),
    ]
    if _should_wrap_xvfb(cfg):
        return [*cfg.xvfb_prefix, *inner]
    return inner


def find_output_gcode_for_stl(stl_path: Path, output_dir: Path) -> Path | None:
    """
    OrcaSlicer typically emits <model>.gcode next to or under outputdir.
    Prefer exact stem match in output_dir.
    """
    candidate = output_dir / f"{stl_path.stem}.gcode"
    if candidate.is_file():
        return candidate
    matches = sorted(
        output_dir.glob(f"{stl_path.stem}*.gcode"),
        key=lambda x: x.stat().st_mtime,
        reverse=True,
    )
    return matches[0] if matches else None


def _snapshot_gcodes(output_dir: Path) -> dict[Path, float]:
    return {p: p.stat().st_mtime for p in output_dir.glob("*.gcode") if p.is_file()}


def _resolve_changed_gcode(
    stl_path: Path,
    output_dir: Path,
    before: dict[Path, float],
) -> Path | None:
    gcode = find_output_gcode_for_stl(stl_path, output_dir)
    if gcode:
        return gcode

    after = _snapshot_gcodes(output_dir)
    changed = [p for p, mtime in after.items() if before.get(p) != mtime]
    if len(changed) == 1:
        return changed[0]

    return None


def run_single_slice(cfg: BatchSliceConfig, stl_path: Path) -> subprocess.CompletedProcess:
    cmd = build_slice_command(cfg, stl_path)
    log.info("Slicing: %s", stl_path.name)
    log.debug("Command: %s", " ".join(cmd))
    env = os.environ.copy()
    # Mesa llvmpipe before Orca starts: Orca may skip GL thumbnail generation if HW GL init fails.
    if sys.platform.startswith("linux"):
        env["LIBGL_ALWAYS_SOFTWARE"] = "1"
        env["GALLIUM_DRIVER"] = "llvmpipe"
    if cfg.force_software_gl:
        env.setdefault("QT_QPA_PLATFORM", "xcb")
        env.setdefault("GDK_BACKEND", "x11")
        env.setdefault("XDG_SESSION_TYPE", "x11")
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=None,
        cwd=str(cfg.output_dir),
        env=env,
    )


def _prepare_model_output_dir(cfg: BatchSliceConfig, stl_path: Path) -> Path:
    if not cfg.output_management.use_subfolders:
        cfg.output_dir.mkdir(parents=True, exist_ok=True)
        return cfg.output_dir

    model_dir = cfg.output_dir / stl_path.stem
    if model_dir.exists() and cfg.output_management.clear_existing:
        shutil.rmtree(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    return model_dir


def process_one_stl(cfg: BatchSliceConfig, stl_path: Path) -> SliceOutcome:
    """
    Run OrcaSlicer for one STL, resolve G-code, then **native-first** previews:
    Prusa-style blocks in G-code (Orca GL) → 3MF plate thumbnail → pyrender → matplotlib.

    Pillow thumbnail fallback runs only after attempting native extraction so placeholders
    are not mistaken for Orca-embedded art.

    Does not catch unexpected exceptions; callers may wrap in try/except for job-level handling.
    """
    before = _snapshot_gcodes(cfg.output_dir) if cfg.output_dir.is_dir() else {}
    model_output_dir = _prepare_model_output_dir(cfg, stl_path)
    proc = run_single_slice(cfg, stl_path)
    if proc.returncode != 0:
        tail_out = (proc.stdout or "").strip()[-4000:]
        tail_err = (proc.stderr or "").strip()[-4000:]
        log.error(
            "OrcaSlicer failed for %s (exit %s)\nstdout:\n%s\nstderr:\n%s",
            stl_path.name,
            proc.returncode,
            tail_out,
            tail_err,
        )
        return SliceOutcome(
            success=False,
            message=f"OrcaSlicer exited with code {proc.returncode}: {(tail_err or tail_out)[:2000]}",
        )

    if proc.stdout and proc.stdout.strip():
        log.debug("stdout (%s): %s", stl_path.name, proc.stdout.strip()[-2000:])
    if proc.stderr and proc.stderr.strip():
        log.debug("stderr (%s): %s", stl_path.name, proc.stderr.strip()[-2000:])

    gcode = _resolve_changed_gcode(stl_path, cfg.output_dir, before)
    if not gcode:
        log.warning("Could not resolve G-code output for %s", stl_path.name)
        return SliceOutcome(success=False, message="G-code output not found after slicing")

    if gcode.is_file():
        target = model_output_dir / f"{stl_path.stem}.gcode"
        if gcode.resolve() != target.resolve():
            if target.exists():
                target.unlink()
            gcode.rename(target)
            log.info("Saved G-code: %s", target.name)
            gcode = target

    if gcode.is_file():
        # Persist metadata before slow preview steps so concurrent GET /v1/status
        # can return pricing fields while thumbnails are still generated.
        write_job_metadata(stl_path, gcode, model_output_dir / "metadata.json")

        ext = ".png" if cfg.preview_image.format.lower() == "png" else ".jpg"
        preview_path = model_output_dir / f"{stl_path.stem}{ext}"
        temp_preview = model_output_dir / f"{stl_path.stem}{ext}.tmp.{uuid.uuid4().hex}"
        scan_full = effective_preview_scan_bytes(cfg, cfg.gcode_scan_bytes)

        try:
            # 1) Native Orca / Prusa-style blocks in G-code (before Pillow fallback could inject fakes).
            exported = export_preview_image_from_gcode(
                gcode,
                temp_preview,
                cfg.preview_image,
                cfg.gcode_scan_bytes,
                cfg_slice=cfg,
                emit_saved_preview_log=False,
            )
            if exported:
                log.info("Success: Extracted native OrcaSlicer thumbnail from G-code.")
            if not exported:
                exported = export_preview_image_via_3mf(
                    cfg.orcaslicer_binary,
                    load_settings_path_string(cfg.load_settings_paths),
                    model_output_dir,
                    stl_path,
                    temp_preview,
                    cfg.preview_image,
                )
            if not exported:
                log.warning(
                    "Warning: Native thumbnail missing in G-code. Falling back to pyrender.",
                )
                # Marketing-grade pyrender: PBR matte plastic, multi-directional soft lighting, 2048
                # supersample path, bbox-centered 10% padding, Pillow sharpen — see thumbnails.py.
                exported = export_preview_image_from_stl_pyrender(
                    stl_path,
                    temp_preview,
                    cfg.preview_image,
                )
            if not exported:
                export_preview_image_from_stl_matplotlib(
                    stl_path,
                    temp_preview,
                    cfg.preview_image,
                )

            maybe_apply_thumbnail_fallback(
                gcode,
                cfg.thumbnail_fallback,
                cfg.gcode_scan_bytes,
            )

            if temp_preview.is_file():
                os.replace(str(temp_preview), str(preview_path))

            if preview_path.is_file() and not gcode_has_thumbnail(gcode, scan_full):
                try:
                    from PIL import Image

                    inject_prusa_thumbnails_from_preview_pil(
                        gcode,
                        Image.open(preview_path).convert("RGB"),
                    )
                except Exception as exc:
                    log.warning("Could not embed mesh preview thumbnails into G-code: %s", exc)
        finally:
            if temp_preview.is_file():
                try:
                    temp_preview.unlink()
                except OSError as exc:
                    log.debug("Could not remove temp preview %s: %s", temp_preview.name, exc)

    log.info("Finished: %s", stl_path.name)
    return SliceOutcome(success=True)
