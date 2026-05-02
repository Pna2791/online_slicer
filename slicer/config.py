"""Load and validate batch-slicing configuration."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import yaml


class ConfigError(ValueError):
    """Invalid or missing configuration."""


def _project_root(config_file: Path) -> Path:
    env = os.environ.get("BATCH_SLICE_ROOT", "").strip()
    if env:
        return Path(os.path.expandvars(os.path.expanduser(env))).resolve()
    return config_file.resolve().parent


def _resolve_path(path: str | Path, project_root: Path) -> Path:
    """
    Resolve a config path: absolute paths stay absolute; relative paths are from project root
    (BATCH_SLICE_ROOT or the config file's directory).
    """
    expanded = os.path.expandvars(os.path.expanduser(str(path)))
    p = Path(expanded)
    if p.is_absolute():
        return p.resolve()
    return (project_root / p).resolve()


def _env_path_override(name: str, project_root: Path) -> Path | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    return _resolve_path(raw, project_root)


@dataclass
class ThumbnailFallbackConfig:
    """Optional post-process when G-code has no embedded thumbnails."""

    enabled: bool = False
    width: int = 48
    height: int = 48
    use_pillow_inject: bool = True
    external_command: str | None = None


@dataclass
class PreviewImageConfig:
    """Export per-model preview image after successful slicing."""

    enabled: bool = True
    format: str = "png"  # png | jpg | jpeg
    width: int = 1024
    height: int = 1024
    jpeg_quality: int = 95


@dataclass
class OutputManagementConfig:
    """Control output layout for each sliced model."""

    use_subfolders: bool = True
    clear_existing: bool = True


@dataclass
class BatchSliceConfig:
    orcaslicer_binary: Path
    load_settings_paths: tuple[Path, ...]
    input_dir: Path
    output_dir: Path
    slice_plate: int = 0
    use_xvfb: str = "auto"  # auto | always | never
    xvfb_prefix: Sequence[str] = field(default_factory=lambda: ("xvfb-run", "-a"))
    log_file: Path | None = None
    log_level: str = "INFO"
    thumbnail_fallback: ThumbnailFallbackConfig = field(default_factory=ThumbnailFallbackConfig)
    preview_image: PreviewImageConfig = field(default_factory=PreviewImageConfig)
    output_management: OutputManagementConfig = field(default_factory=OutputManagementConfig)
    gcode_scan_bytes: int = 256_000
    #: When True, slice subprocess gets Mesa llvmpipe / X11-friendly env (Docker headless).
    force_software_gl: bool = True
    #: Written into machine JSON presets so Orca embeds Prusa-style thumbnails in G-code when GL works.
    #: Orca 2.2.x rejects very large sizes (e.g. 1024²); preview_image still targets API output (e.g. 1024²).
    gcode_thumbnails: str = "32x32/PNG, 300x300/PNG"
    #: Max bytes of G-code read when hunting embedded thumbnails for preview (0 = use heuristic cap).
    gcode_preview_scan_bytes: int = 0
    #: Extra CLI tokens appended before the STL path (e.g. build-specific flags). Orca 2.2 ``--help``
    #: does not list ``--export-gcode``; only add flags your binary accepts.
    slice_extra_cli_args: tuple[str, ...] = field(default_factory=tuple)

    def validate(self, for_slice: bool = True) -> None:
        if not self.orcaslicer_binary.is_file():
            raise ConfigError(f"OrcaSlicer binary not found: {self.orcaslicer_binary}")
        for p in self.load_settings_paths:
            if not p.is_file():
                raise ConfigError(f"Settings file not found: {p}")
        if not self.input_dir.is_dir():
            raise ConfigError(f"Input directory not found: {self.input_dir}")
        if self.preview_image.format.lower() not in {"png", "jpg", "jpeg"}:
            raise ConfigError("preview_image.format must be one of: png, jpg, jpeg")
        if self.preview_image.width <= 0 or self.preview_image.height <= 0:
            raise ConfigError("preview_image width/height must be positive integers")
        if for_slice:
            self.output_dir.mkdir(parents=True, exist_ok=True)

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, project_root: Path) -> BatchSliceConfig:
        try:
            binary = _resolve_path(data["orcaslicer_binary"], project_root)
        except KeyError as exc:
            raise ConfigError("Missing required key: orcaslicer_binary") from exc

        load_settings = data.get("load_settings")
        if load_settings is None:
            raise ConfigError("Missing required key: load_settings (string or list of paths)")
        paths = _normalize_load_settings(load_settings, project_root)

        try:
            input_dir = _resolve_path(data["input_dir"], project_root)
            output_dir = _resolve_path(data["output_dir"], project_root)
        except KeyError as exc:
            raise ConfigError("Missing required keys: input_dir and/or output_dir") from exc

        orca_env = _env_path_override("ORCA_PATH", project_root)
        if orca_env is not None:
            binary = orca_env
        input_env = _env_path_override("INPUT_DIR", project_root)
        if input_env is not None:
            input_dir = input_env
        output_env = _env_path_override("OUTPUT_DIR", project_root)
        if output_env is not None:
            output_dir = output_env

        thumb_raw = data.get("thumbnail_fallback") or {}
        thumb = ThumbnailFallbackConfig(
            enabled=bool(thumb_raw.get("enabled", False)),
            width=int(thumb_raw.get("width", 48)),
            height=int(thumb_raw.get("height", 48)),
            use_pillow_inject=bool(thumb_raw.get("use_pillow_inject", True)),
            external_command=thumb_raw.get("external_command"),
        )
        preview_raw = data.get("preview_image") or {}
        preview = PreviewImageConfig(
            enabled=bool(preview_raw.get("enabled", True)),
            format=str(preview_raw.get("format", "png")).lower(),
            width=int(preview_raw.get("width", 1024)),
            height=int(preview_raw.get("height", 1024)),
            jpeg_quality=int(preview_raw.get("jpeg_quality", 95)),
        )
        output_raw = data.get("output_management") or {}
        output_management = OutputManagementConfig(
            use_subfolders=bool(output_raw.get("use_subfolders", True)),
            clear_existing=bool(output_raw.get("clear_existing", True)),
        )

        xvfb_list = data.get("xvfb_prefix", ["xvfb-run", "-a"])
        if isinstance(xvfb_list, str):
            xvfb_prefix_seq: tuple[str, ...] = tuple(xvfb_list.split())
        else:
            xvfb_prefix_seq = tuple(str(x) for x in xvfb_list)

        log_file = data.get("log_file")
        log_path = _resolve_path(log_file, project_root) if log_file else None

        return cls(
            orcaslicer_binary=binary,
            load_settings_paths=paths,
            input_dir=input_dir,
            output_dir=output_dir,
            slice_plate=int(data.get("slice", 0)),
            use_xvfb=str(data.get("use_xvfb", "auto")).lower(),
            xvfb_prefix=xvfb_prefix_seq,
            log_file=log_path,
            log_level=str(data.get("log_level", "INFO")).upper(),
            thumbnail_fallback=thumb,
            preview_image=preview,
            output_management=output_management,
            gcode_scan_bytes=int(data.get("gcode_scan_bytes", 256_000)),
            force_software_gl=bool(data.get("force_software_gl", True)),
            gcode_thumbnails=str(data.get("gcode_thumbnails", "32x32/PNG, 300x300/PNG")).strip(),
            gcode_preview_scan_bytes=int(data.get("gcode_preview_scan_bytes", 0)),
            slice_extra_cli_args=_tuple_str_args(data.get("slice_extra_cli_args")),
        )


def _tuple_str_args(raw: Any) -> tuple[str, ...]:
    if raw is None:
        return ()
    if isinstance(raw, str):
        return tuple(raw.split())
    if isinstance(raw, (list, tuple)):
        return tuple(str(x) for x in raw if str(x).strip())
    raise ConfigError("slice_extra_cli_args must be a list of strings or a whitespace-separated string")


def _normalize_load_settings(
    value: str | Sequence[str],
    project_root: Path,
) -> tuple[Path, ...]:
    if isinstance(value, str):
        parts = [p.strip() for p in value.replace(";", "\n").splitlines() if p.strip()]
    else:
        parts = [str(p).strip() for p in value if str(p).strip()]
    if not parts:
        raise ConfigError("load_settings must contain at least one path")
    return tuple(_resolve_path(p, project_root) for p in parts)


def load_settings_path_string(paths: Sequence[Path]) -> str:
    """OrcaSlicer accepts semicolon-separated JSON paths for --load-settings."""
    return ";".join(str(p) for p in paths)


def load_config_file(path: Path) -> BatchSliceConfig:
    path = path.resolve()
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    if suffix in (".yaml", ".yml"):
        data = yaml.safe_load(text)
    elif suffix == ".json":
        data = json.loads(text)
    else:
        raise ConfigError(f"Unsupported config format: {suffix} (use .yaml, .yml, or .json)")
    if not isinstance(data, dict):
        raise ConfigError("Configuration root must be a mapping/object")
    root = _project_root(path)
    return BatchSliceConfig.from_dict(data, project_root=root)
