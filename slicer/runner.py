"""Build OrcaSlicer commands and run sequential batch jobs."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from pathlib import Path

from slicer.config import BatchSliceConfig, load_settings_path_string
from slicer.metadata import write_job_metadata
from slicer.thumbnails import (
    export_preview_image_from_gcode,
    export_preview_image_from_stl_matplotlib,
    export_preview_image_from_stl_pyrender,
    export_preview_image_via_3mf,
    maybe_apply_thumbnail_fallback,
)

log = logging.getLogger(__name__)


def _infer_orca_config_type(data: dict) -> str | None:
    if "type" in data and str(data["type"]).strip():
        return str(data["type"]).strip()

    keys = set(data.keys())
    if "printer_settings_id" in keys or any(k.startswith("machine_") for k in keys):
        return "machine"
    if "print_settings_id" in keys:
        return "process"
    if "filament_settings_id" in keys or any(k.startswith("filament_") for k in keys):
        return "filament"
    return None


def _prepare_load_settings_paths(cfg: BatchSliceConfig) -> tuple[Path, ...]:
    """
    OrcaSlicer may reject user-exported JSON presets that omit the top-level `type`.
    When detected, create a typed copy in output_dir and use that path.
    """
    prepared: list[Path] = []
    prepared_types: list[str | None] = []
    replaceable_types = {"machine", "process"}
    generated_dir = cfg.output_dir / ".generated_presets"
    generated_dir.mkdir(parents=True, exist_ok=True)

    for path in cfg.load_settings_paths:
        if path.suffix.lower() != ".json":
            prepared.append(path)
            prepared_types.append(None)
            continue

        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            prepared.append(path)
            prepared_types.append(None)
            continue

        if not isinstance(data, dict):
            prepared.append(path)
            prepared_types.append(None)
            continue

        inferred = _infer_orca_config_type(data)
        if not inferred:
            prepared.append(path)
            prepared_types.append(None)
            continue

        if str(data.get("type", "")).strip():
            candidate_path = path
        else:
            typed = dict(data)
            typed["type"] = inferred
            generated_path = generated_dir / f"{path.stem}.typed.json"
            generated_path.write_text(
                json.dumps(typed, ensure_ascii=False, indent=4) + "\n",
                encoding="utf-8",
            )
            candidate_path = generated_path
            log.info(
                "Prepared typed preset for OrcaSlicer: %s -> %s (%s)",
                path.name,
                generated_path.name,
                inferred,
            )

        if inferred in replaceable_types and inferred in prepared_types:
            idx = prepared_types.index(inferred)
            replaced = prepared[idx]
            prepared[idx] = candidate_path
            log.warning(
                "Multiple %s presets in load_settings; using last one (%s), replacing %s",
                inferred,
                candidate_path.name,
                replaced.name,
            )
            continue

        prepared.append(candidate_path)
        prepared_types.append(inferred)

    return tuple(prepared)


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
        str(stl_path),
    ]
    if _should_wrap_xvfb(cfg):
        return [*cfg.xvfb_prefix, *inner]
    return inner


def list_stl_files(input_dir: Path) -> list[Path]:
    files: list[Path] = []
    for p in sorted(input_dir.iterdir()):
        if p.is_file() and p.suffix.lower() == ".stl":
            files.append(p)
    return files


def find_output_gcode_for_stl(stl_path: Path, output_dir: Path) -> Path | None:
    """
    OrcaSlicer typically emits <model>.gcode next to or under outputdir.
    Prefer exact stem match in output_dir.
    """
    candidate = output_dir / f"{stl_path.stem}.gcode"
    if candidate.is_file():
        return candidate
    # Some builds may prefix; pick newest matching stem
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
    return subprocess.run(
        cmd,
        check=False,
        capture_output=True,
        text=True,
        timeout=None,
        cwd=str(cfg.output_dir),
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


def run_batch(cfg: BatchSliceConfig) -> int:
    """
    Slice each STL in input_dir sequentially. Returns exit code (0 if all ok).
    """
    cfg.validate()
    cfg.load_settings_paths = _prepare_load_settings_paths(cfg)
    stls = list_stl_files(cfg.input_dir)
    if not stls:
        log.error("No .stl files found in %s", cfg.input_dir)
        return 2

    log.info("Found %d STL file(s); processing sequentially", len(stls))
    failures: list[str] = []

    for stl in stls:
        try:
            before = _snapshot_gcodes(cfg.output_dir) if cfg.output_dir.is_dir() else {}
            model_output_dir = _prepare_model_output_dir(cfg, stl)
            proc = run_single_slice(cfg, stl)
            if proc.returncode != 0:
                log.error(
                    "OrcaSlicer failed for %s (exit %s)\nstdout:\n%s\nstderr:\n%s",
                    stl.name,
                    proc.returncode,
                    (proc.stdout or "").strip()[-4000:],
                    (proc.stderr or "").strip()[-4000:],
                )
                failures.append(stl.name)
                continue

            if proc.stdout and proc.stdout.strip():
                log.debug("stdout (%s): %s", stl.name, proc.stdout.strip()[-2000:])
            if proc.stderr and proc.stderr.strip():
                log.debug("stderr (%s): %s", stl.name, proc.stderr.strip()[-2000:])

            gcode = _resolve_changed_gcode(stl, cfg.output_dir, before)
            if not gcode:
                log.warning("Could not resolve G-code output for %s", stl.name)

            if gcode and gcode.is_file():
                target = model_output_dir / f"{stl.stem}.gcode"
                if gcode.resolve() != target.resolve():
                    if target.exists():
                        target.unlink()
                    gcode.rename(target)
                    log.info("Saved G-code: %s", target.name)
                    gcode = target

            if gcode and gcode.is_file():
                maybe_apply_thumbnail_fallback(
                    gcode,
                    cfg.thumbnail_fallback,
                    cfg.gcode_scan_bytes,
                )
                ext = ".png" if cfg.preview_image.format.lower() == "png" else ".jpg"
                preview_path = model_output_dir / f"{stl.stem}{ext}"
                exported = export_preview_image_via_3mf(
                    cfg.orcaslicer_binary,
                    load_settings_path_string(cfg.load_settings_paths),
                    model_output_dir,
                    stl,
                    preview_path,
                    cfg.preview_image,
                )
                if not exported:
                    exported = export_preview_image_from_gcode(
                        gcode,
                        preview_path,
                        cfg.preview_image,
                        cfg.gcode_scan_bytes,
                    )
                if not exported:
                    exported = export_preview_image_from_stl_pyrender(
                        stl,
                        preview_path,
                        cfg.preview_image,
                    )
                if not exported:
                    export_preview_image_from_stl_matplotlib(
                        stl,
                        preview_path,
                        cfg.preview_image,
                    )
                write_job_metadata(stl, gcode, model_output_dir / "metadata.json")

            log.info("Finished: %s", stl.name)

        except Exception:  # noqa: BLE001 — keep batch alive on unexpected errors
            log.exception("Unexpected error while slicing %s", stl.name)
            failures.append(stl.name)

    if failures:
        log.error("Completed with %d failure(s): %s", len(failures), ", ".join(failures))
        return 1

    log.info("All %d job(s) completed successfully", len(stls))
    return 0
