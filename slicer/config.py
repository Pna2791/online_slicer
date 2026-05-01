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


def _expand(path: str | Path) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(str(path)))).resolve()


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
    def from_dict(cls, data: dict[str, Any]) -> BatchSliceConfig:
        try:
            binary = _expand(data["orcaslicer_binary"])
        except KeyError as exc:
            raise ConfigError("Missing required key: orcaslicer_binary") from exc

        load_settings = data.get("load_settings")
        if load_settings is None:
            raise ConfigError("Missing required key: load_settings (string or list of paths)")
        paths = _normalize_load_settings(load_settings)

        try:
            input_dir = _expand(data["input_dir"])
            output_dir = _expand(data["output_dir"])
        except KeyError as exc:
            raise ConfigError("Missing required keys: input_dir and/or output_dir") from exc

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
        log_path = _expand(log_file) if log_file else None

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
        )


def _normalize_load_settings(value: str | Sequence[str]) -> tuple[Path, ...]:
    if isinstance(value, str):
        parts = [p.strip() for p in value.replace(";", "\n").splitlines() if p.strip()]
    else:
        parts = [str(p).strip() for p in value if str(p).strip()]
    if not parts:
        raise ConfigError("load_settings must contain at least one path")
    return tuple(_expand(p) for p in parts)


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
    return BatchSliceConfig.from_dict(data)
