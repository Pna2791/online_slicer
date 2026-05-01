"""Parse G-code comments/motions and emit per-job metadata JSON."""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

_RE_FILAMENT_MM = re.compile(r"^;\s*filament used \[mm\]\s*=\s*([0-9.]+)\s*$", re.IGNORECASE)
_RE_FILAMENT_CM3 = re.compile(r"^;\s*filament used \[cm3\]\s*=\s*([0-9.]+)\s*$", re.IGNORECASE)
_RE_FILAMENT_G = re.compile(r"^;\s*total filament used \[g\]\s*=\s*([0-9.]+)\s*$", re.IGNORECASE)
_RE_FILAMENT_DENSITY = re.compile(r"^;\s*filament_density\s*[:=]\s*([0-9.]+)\s*$", re.IGNORECASE)
_RE_FILAMENT_DIAMETER = re.compile(r"^;\s*filament_diameter\s*[:=]\s*([0-9.]+)\s*$", re.IGNORECASE)
_RE_EST_TIME = re.compile(
    r"^;\s*estimated printing time \(normal mode\)\s*=\s*(.+?)\s*$",
    re.IGNORECASE,
)
_RE_MOVE = re.compile(r"^[GMT]\d+\s", re.IGNORECASE)
_RE_VAL = re.compile(r"([XYZE])([-+]?\d*\.?\d+)")

# When the slicer profile has filament_density unset (0), weight in comments is 0 g but
# volume (mm / cm³) is still valid. Assume PLA-like density; override by setting density in the profile.
_DEFAULT_FILAMENT_DENSITY_G_CM3 = 1.24


@dataclass
class ModelDimensions:
    x_mm: float | None
    y_mm: float | None
    z_mm: float | None


@dataclass
class JobMetadata:
    filename: str
    timestamp: str
    filament_used_mm: float | None
    filament_used_g: float | None
    estimated_print_time: str | None
    model_dimensions: ModelDimensions
    file_size_bytes: int


def _parse_estimated_time_seconds(value: str) -> int | None:
    total = 0
    matched = False
    for amount, unit in re.findall(r"(\d+)\s*([hms])", value.lower()):
        matched = True
        n = int(amount)
        if unit == "h":
            total += n * 3600
        elif unit == "m":
            total += n * 60
        else:
            total += n
    return total if matched else None


def _calc_filament_grams(filament_mm: float | None, diameter_mm: float | None, density_g_cm3: float | None) -> float | None:
    if filament_mm is None or not diameter_mm or not density_g_cm3:
        return None
    radius_mm = diameter_mm / 2.0
    volume_mm3 = 3.141592653589793 * radius_mm * radius_mm * filament_mm
    volume_cm3 = volume_mm3 / 1000.0
    return round(volume_cm3 * density_g_cm3, 2)


def _extract_model_dimensions(gcode_path: Path) -> ModelDimensions:
    min_x = min_y = min_z = None
    max_x = max_y = max_z = None
    current_x = current_y = current_z = None

    with gcode_path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            if not line or line.startswith(";") or not _RE_MOVE.match(line):
                continue
            coords = {k: float(v) for k, v in _RE_VAL.findall(line)}
            if "X" in coords:
                current_x = coords["X"]
            if "Y" in coords:
                current_y = coords["Y"]
            if "Z" in coords:
                current_z = coords["Z"]

            # Count only depositing moves in relative-extrusion workflows.
            if coords.get("E", 0.0) <= 0.0:
                continue
            if current_x is not None:
                min_x = current_x if min_x is None else min(min_x, current_x)
                max_x = current_x if max_x is None else max(max_x, current_x)
            if current_y is not None:
                min_y = current_y if min_y is None else min(min_y, current_y)
                max_y = current_y if max_y is None else max(max_y, current_y)
            if current_z is not None:
                min_z = current_z if min_z is None else min(min_z, current_z)
                max_z = current_z if max_z is None else max(max_z, current_z)

    def _span(a: float | None, b: float | None) -> float | None:
        if a is None or b is None:
            return None
        return round(max(0.0, b - a), 3)

    return ModelDimensions(
        x_mm=_span(min_x, max_x),
        y_mm=_span(min_y, max_y),
        z_mm=_span(min_z, max_z),
    )


def _resolve_filament_used_g(
    summary_filament_g: float | None,
    filament_mm: float | None,
    filament_cm3: float | None,
    filament_diameter: float | None,
    filament_density: float | None,
) -> float | None:
    """Prefer the slicer summary line; otherwise derive from cm³ or length × cross-section."""
    if summary_filament_g is not None and summary_filament_g > 0:
        return round(summary_filament_g, 2)

    density_eff = filament_density if filament_density else _DEFAULT_FILAMENT_DENSITY_G_CM3

    if filament_cm3 is not None and filament_cm3 > 0:
        return round(filament_cm3 * density_eff, 2)

    return _calc_filament_grams(filament_mm, filament_diameter, density_eff)


def build_job_metadata(stl_path: Path, gcode_path: Path) -> JobMetadata:
    filament_mm: float | None = None
    filament_cm3: float | None = None
    summary_filament_g: float | None = None
    filament_density: float | None = None
    filament_diameter: float | None = None
    estimated_print_time: str | None = None

    with gcode_path.open("r", encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.strip()
            m = _RE_FILAMENT_MM.match(line)
            if m:
                filament_mm = float(m.group(1))
                continue
            m = _RE_FILAMENT_CM3.match(line)
            if m:
                filament_cm3 = float(m.group(1))
                continue
            m = _RE_FILAMENT_G.match(line)
            if m:
                summary_filament_g = float(m.group(1))
                continue
            m = _RE_FILAMENT_DENSITY.match(line)
            if m:
                parsed = float(m.group(1))
                filament_density = parsed if parsed > 0 else None
                continue
            m = _RE_FILAMENT_DIAMETER.match(line)
            if m:
                filament_diameter = float(m.group(1))
                continue
            m = _RE_EST_TIME.match(line)
            if m:
                estimated_print_time = m.group(1)

    filament_g = _resolve_filament_used_g(
        summary_filament_g,
        filament_mm,
        filament_cm3,
        filament_diameter,
        filament_density,
    )

    # Normalize printable time format if parsing succeeds.
    secs = _parse_estimated_time_seconds(estimated_print_time or "")
    if secs is not None:
        h = secs // 3600
        m = (secs % 3600) // 60
        s = secs % 60
        estimated_print_time = f"{h}h {m}m {s}s"

    return JobMetadata(
        filename=stl_path.name,
        timestamp=datetime.now(timezone.utc).isoformat(),
        filament_used_mm=filament_mm,
        filament_used_g=filament_g,
        estimated_print_time=estimated_print_time,
        model_dimensions=_extract_model_dimensions(gcode_path),
        file_size_bytes=gcode_path.stat().st_size,
    )


def write_job_metadata(stl_path: Path, gcode_path: Path, metadata_path: Path) -> None:
    metadata = build_job_metadata(stl_path, gcode_path)
    payload = asdict(metadata)
    metadata_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
