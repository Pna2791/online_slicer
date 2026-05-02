"""Build OrcaSlicer batch jobs and run sequential directory scans."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from slicer.config import BatchSliceConfig
from slicer.processor import build_slice_command, process_one_stl

log = logging.getLogger(__name__)


# OrcaSlicer 2.2.x validates this string; do not use 1024² here.
_ORCA_SAFE_GCODE_THUMBNAILS = "32x32/PNG, 300x300/PNG"


def _merge_gcode_thumbnails_into_machine_preset(
    cfg: BatchSliceConfig,
    machine_preset_path: Path,
    generated_dir: Path,
) -> Path:
    """
    If ``cfg.gcode_thumbnails`` is set, write a **machine (printer) preset** JSON copy with an
    explicit ``thumbnails`` key (default ``32x32/PNG, 300x300/PNG``) so Orca can embed Prusa-style
    blocks in G-code when GL thumbnail generation succeeds (see ``process_one_stl`` native-first path).
    """
    hint = (cfg.gcode_thumbnails or "").strip() or _ORCA_SAFE_GCODE_THUMBNAILS
    if not hint:
        return machine_preset_path
    try:
        mj = json.loads(machine_preset_path.read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("Could not read machine preset for thumbnail merge %s: %s", machine_preset_path, exc)
        return machine_preset_path
    if not isinstance(mj, dict):
        return machine_preset_path
    if mj.get("thumbnails") == hint:
        return machine_preset_path
    merged = dict(mj)
    merged["thumbnails"] = hint
    out = generated_dir / f"{machine_preset_path.stem}.thumb.json"
    out.write_text(json.dumps(merged, ensure_ascii=False, indent=4) + "\n", encoding="utf-8")
    log.info("Merged gcode_thumbnails into machine preset: %s", out.name)
    return out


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


def prepare_load_settings_paths(cfg: BatchSliceConfig) -> tuple[Path, ...]:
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

        if inferred == "machine":
            candidate_path = _merge_gcode_thumbnails_into_machine_preset(
                cfg, candidate_path, generated_dir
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


def list_stl_files(input_dir: Path) -> list[Path]:
    files: list[Path] = []
    for p in sorted(input_dir.iterdir()):
        if p.is_file() and p.suffix.lower() == ".stl":
            files.append(p)
    return files


def run_batch(cfg: BatchSliceConfig) -> int:
    """
    Slice each STL in input_dir sequentially. Returns exit code (0 if all ok).
    """
    cfg.validate()
    cfg.load_settings_paths = prepare_load_settings_paths(cfg)
    stls = list_stl_files(cfg.input_dir)
    if not stls:
        log.error("No .stl files found in %s", cfg.input_dir)
        return 2

    log.info("Found %d STL file(s); processing sequentially", len(stls))
    failures: list[str] = []

    for stl in stls:
        try:
            outcome = process_one_stl(cfg, stl)
            if not outcome.success:
                log.error("Slice failed for %s: %s", stl.name, outcome.message)
                failures.append(stl.name)
        except Exception:  # noqa: BLE001 — keep batch alive on unexpected errors
            log.exception("Unexpected error while slicing %s", stl.name)
            failures.append(stl.name)

    if failures:
        log.error("Completed with %d failure(s): %s", len(failures), ", ".join(failures))
        return 1

    log.info("All %d job(s) completed successfully", len(stls))
    return 0
