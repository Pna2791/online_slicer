"""Detect and optionally inject G-code thumbnails (headless / CLI fallback)."""

from __future__ import annotations

import base64
import io
import logging
import re
import subprocess
import tempfile
import zipfile
from pathlib import Path

from slicer.config import PreviewImageConfig, ThumbnailFallbackConfig

log = logging.getLogger(__name__)

_THUMB_BEGIN = re.compile(rb"thumbnail\s+begin", re.IGNORECASE)
_THUMB_BLOCK = re.compile(
    rb";\s*thumbnail\s+begin\s+(\d+)x(\d+)\s+\d+\s*\n(.*?)\n;\s*thumbnail\s+end",
    re.IGNORECASE | re.DOTALL,
)


def gcode_has_thumbnail(gcode_path: Path, scan_bytes: int) -> bool:
    """Return True if the file appears to contain Prusa-style thumbnail blocks."""
    try:
        with gcode_path.open("rb") as fh:
            chunk = fh.read(max(0, scan_bytes))
    except OSError as exc:
        log.warning("Could not read G-code for thumbnail check %s: %s", gcode_path, exc)
        return False
    return _THUMB_BEGIN.search(chunk) is not None


def inject_placeholder_thumbnail_pillow(
    gcode_path: Path,
    width: int,
    height: int,
) -> bool:
    """
    Prepend a minimal Prusa-style thumbnail block using a solid PNG from Pillow.

    Returns True if injection ran successfully.
    """
    try:
        from PIL import Image  # type: ignore[import-untyped]
    except ImportError:
        log.error("Pillow is not installed; cannot inject thumbnail into %s", gcode_path)
        return False

    img = Image.new("RGB", (width, height), color=(64, 64, 72))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    raw_png = buf.getvalue()
    b64 = base64.b64encode(raw_png).decode("ascii")
    lines = [b64[i : i + 76] for i in range(0, len(b64), 76)]
    block_lines = [
        f"; thumbnail begin {width}x{height} {len(b64)}",
        *[f"; {line}" for line in lines],
        "; thumbnail end",
        "",
    ]
    block = "\n".join(block_lines)

    try:
        original = gcode_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        log.error("Failed to read G-code %s: %s", gcode_path, exc)
        return False

    gcode_path.write_text(block + original, encoding="utf-8")
    log.info("Injected %dx%d placeholder thumbnail into %s", width, height, gcode_path.name)
    return True


def run_external_thumbnail_command(command_template: str, gcode_path: Path) -> bool:
    """
    Run a user-defined post-processor. Use {gcode} as a placeholder for the file path.

    Example: ``python -m thumby {gcode}``
    """
    cmd = command_template.format(gcode=str(gcode_path))
    try:
        result = subprocess.run(
            cmd,
            shell=True,
            capture_output=True,
            text=True,
            check=False,
            timeout=600,
        )
    except subprocess.TimeoutExpired:
        log.error("Thumbnail external command timed out for %s", gcode_path)
        return False
    except OSError as exc:
        log.error("Failed to run thumbnail command for %s: %s", gcode_path, exc)
        return False

    if result.returncode != 0:
        log.error(
            "Thumbnail external command failed (%s) rc=%s stderr=%s",
            gcode_path.name,
            result.returncode,
            (result.stderr or "").strip()[:2000],
        )
        return False
    log.info("Thumbnail external command succeeded for %s", gcode_path.name)
    return True


def maybe_apply_thumbnail_fallback(
    gcode_path: Path,
    cfg: ThumbnailFallbackConfig,
    scan_bytes: int,
) -> None:
    if not cfg.enabled or not gcode_path.is_file():
        return
    if gcode_has_thumbnail(gcode_path, scan_bytes):
        log.debug("G-code already contains thumbnails: %s", gcode_path.name)
        return

    log.warning("No embedded thumbnails in %s; running fallback", gcode_path.name)

    if cfg.external_command:
        run_external_thumbnail_command(cfg.external_command, gcode_path)
    elif not cfg.use_pillow_inject:
        log.warning(
            "Thumbnail fallback has no external_command and use_pillow_inject is false; skipping",
        )
        return

    if cfg.use_pillow_inject and not gcode_has_thumbnail(gcode_path, scan_bytes):
        inject_placeholder_thumbnail_pillow(gcode_path, cfg.width, cfg.height)


def _extract_largest_embedded_thumbnail(gcode_path: Path, scan_bytes: int) -> bytes | None:
    try:
        with gcode_path.open("rb") as fh:
            blob = fh.read(max(0, scan_bytes))
    except OSError as exc:
        log.warning("Could not read G-code for thumbnail extraction %s: %s", gcode_path, exc)
        return None

    best_area = -1
    best_png: bytes | None = None
    for match in _THUMB_BLOCK.finditer(blob):
        width = int(match.group(1))
        height = int(match.group(2))
        b64_lines = re.sub(rb"\s+", b"", match.group(3).replace(b";", b""))
        try:
            raw = base64.b64decode(b64_lines, validate=True)
        except Exception:
            continue
        area = width * height
        if area > best_area:
            best_area = area
            best_png = raw

    return best_png


def export_preview_image_from_gcode(
    gcode_path: Path,
    output_image_path: Path,
    cfg: PreviewImageConfig,
    scan_bytes: int,
) -> bool:
    """
    Export a normalized preview image (PNG/JPG) from embedded G-code thumbnails.
    """
    if not cfg.enabled:
        return False

    try:
        from PIL import Image  # type: ignore[import-untyped]
    except ImportError:
        log.error("Pillow is not installed; cannot export preview image for %s", gcode_path.name)
        return False

    raw_thumb = _extract_largest_embedded_thumbnail(gcode_path, scan_bytes)
    if not raw_thumb:
        log.warning("No embedded thumbnail found in %s; preview image not generated", gcode_path.name)
        return False

    try:
        img = Image.open(io.BytesIO(raw_thumb))
        img.load()
    except Exception as exc:
        log.warning("Failed to decode embedded thumbnail in %s: %s", gcode_path.name, exc)
        return False

    resized = img.convert("RGB").resize((cfg.width, cfg.height), Image.Resampling.LANCZOS)
    output_image_path.parent.mkdir(parents=True, exist_ok=True)

    fmt = "PNG" if cfg.format.lower() == "png" else "JPEG"
    save_kwargs = {"format": fmt}
    if fmt == "JPEG":
        save_kwargs["quality"] = int(cfg.jpeg_quality)
        save_kwargs["optimize"] = True

    resized.save(output_image_path, **save_kwargs)

    # Verify required dimensions.
    with Image.open(output_image_path) as verify_img:
        if verify_img.size != (cfg.width, cfg.height):
            log.error(
                "Preview image has invalid size for %s: got %sx%s expected %sx%s",
                output_image_path.name,
                verify_img.size[0],
                verify_img.size[1],
                cfg.width,
                cfg.height,
            )
            return False

    log.info("Saved preview image: %s", output_image_path.name)
    return True


def export_preview_image_via_3mf(
    orcaslicer_binary: Path,
    load_settings_arg: str,
    output_dir: Path,
    stl_path: Path,
    output_image_path: Path,
    cfg: PreviewImageConfig,
) -> bool:
    """
    Export a temporary 3MF via OrcaSlicer and extract rendered plate preview image.
    """
    if not cfg.enabled:
        return False
    try:
        from PIL import Image  # type: ignore[import-untyped]
    except ImportError:
        log.error("Pillow is not installed; cannot export preview image for %s", stl_path.name)
        return False

    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        suffix=".3mf",
        prefix=f"{stl_path.stem}.",
        dir=str(output_dir),
        delete=False,
    ) as tmp:
        tmp_3mf = Path(tmp.name)

    cmd = [
        str(orcaslicer_binary),
        "--load-settings",
        load_settings_arg,
        "--export-3mf",
        str(tmp_3mf),
        str(stl_path),
    ]
    result = subprocess.run(cmd, check=False, capture_output=True, text=True, timeout=300)
    if result.returncode != 0:
        log.warning(
            "3MF export failed for preview %s (exit %s): %s",
            stl_path.name,
            result.returncode,
            (result.stderr or result.stdout or "").strip()[-2000:],
        )
        try:
            tmp_3mf.unlink(missing_ok=True)
        except OSError:
            pass
        return False

    candidate_names = (
        "Metadata/plate_1.png",
        "Metadata/top_1.png",
        "Metadata/plate_no_light_1.png",
    )
    raw_image: bytes | None = None
    try:
        with zipfile.ZipFile(tmp_3mf) as zf:
            for name in candidate_names:
                if name in zf.namelist():
                    raw_image = zf.read(name)
                    break
    except Exception as exc:
        log.warning("Could not read temporary 3MF for %s: %s", stl_path.name, exc)
    finally:
        try:
            tmp_3mf.unlink(missing_ok=True)
        except OSError:
            pass

    if not raw_image:
        log.warning("No preview image found inside 3MF for %s", stl_path.name)
        return False

    try:
        img = Image.open(io.BytesIO(raw_image))
        img.load()
    except Exception as exc:
        log.warning("Failed to decode preview image from 3MF for %s: %s", stl_path.name, exc)
        return False

    resized = img.convert("RGB").resize((cfg.width, cfg.height), Image.Resampling.LANCZOS)
    fmt = "PNG" if cfg.format.lower() == "png" else "JPEG"
    save_kwargs = {"format": fmt}
    if fmt == "JPEG":
        save_kwargs["quality"] = int(cfg.jpeg_quality)
        save_kwargs["optimize"] = True
    resized.save(output_image_path, **save_kwargs)

    with Image.open(output_image_path) as verify_img:
        if verify_img.size != (cfg.width, cfg.height):
            log.error(
                "Preview image has invalid size for %s: got %sx%s expected %sx%s",
                output_image_path.name,
                verify_img.size[0],
                verify_img.size[1],
                cfg.width,
                cfg.height,
            )
            return False

    log.info("Saved preview image: %s", output_image_path.name)
    return True
