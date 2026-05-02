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
from typing import Any

import numpy as np

from slicer.config import BatchSliceConfig, PreviewImageConfig, ThumbnailFallbackConfig

log = logging.getLogger(__name__)

_THUMB_BEGIN = re.compile(rb"thumbnail\s+begin", re.IGNORECASE)
_THUMB_BLOCK = re.compile(
    rb";\s*thumbnail\s+begin\s+(\d+)x(\d+)\s+\d+\s*\n(.*?)\n;\s*thumbnail\s+end",
    re.IGNORECASE | re.DOTALL,
)


def _preview_scan_byte_count(cfg_slice: BatchSliceConfig | None, scan_bytes: int) -> int:
    """Prefer a large head read so embedded PNG blocks (usually near file start) are found."""
    if cfg_slice is not None:
        custom = int(cfg_slice.gcode_preview_scan_bytes)
        if custom > 0:
            return custom
        return max(int(scan_bytes), 16 * 1024 * 1024)
    return int(scan_bytes)


def effective_preview_scan_bytes(cfg_slice: BatchSliceConfig | None, scan_bytes: int) -> int:
    """Public alias for :func:`_preview_scan_byte_count` (used after slicing to detect embedded thumbs)."""
    return _preview_scan_byte_count(cfg_slice, scan_bytes)


def _read_gcode_head_bytes(gcode_path: Path, max_bytes: int) -> bytes:
    try:
        size = gcode_path.stat().st_size
    except OSError as exc:
        log.warning("Could not stat G-code for thumbnail scan %s: %s", gcode_path, exc)
        return b""
    n = min(max(1, max_bytes), size, 64 * 1024 * 1024)
    try:
        with gcode_path.open("rb") as fh:
            return fh.read(n)
    except OSError as exc:
        log.warning("Could not read G-code for thumbnail scan %s: %s", gcode_path, exc)
        return b""


def _extract_largest_embedded_thumbnail_from_bytes(blob: bytes) -> bytes | None:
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


def inject_prusa_thumbnails_from_preview_pil(
    gcode_path: Path,
    rgb: Any,
    sizes: tuple[tuple[int, int], ...] = ((300, 300), (32, 32)),
) -> bool:
    """
    Prepend Prusa/Orca-style ``; thumbnail begin`` PNG blocks from a mesh preview image.

    Orca may write ``thumbnails =`` in the G-code tail without embedding blocks when GL
    thumbnail generation fails; this restores firmware-friendly blocks from pyrender/matplotlib.
    """
    try:
        from PIL import Image  # type: ignore[import-untyped]
    except ImportError:
        log.error("Pillow is not installed; cannot inject preview thumbnails into %s", gcode_path)
        return False

    parts: list[str] = []
    for w, h in sizes:
        tile = rgb.convert("RGB").resize((w, h), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        tile.save(buf, format="PNG")
        raw_png = buf.getvalue()
        b64 = base64.b64encode(raw_png).decode("ascii")
        lines = [b64[i : i + 76] for i in range(0, len(b64), 76)]
        parts.append(f"; thumbnail begin {w}x{h} {len(b64)}")
        parts.extend(f"; {ln}" for ln in lines)
        parts.append("; thumbnail end")
        parts.append("")

    block = "\n".join(parts)
    try:
        original = gcode_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        log.error("Failed to read G-code %s: %s", gcode_path, exc)
        return False

    gcode_path.write_text(block + original, encoding="utf-8")
    log.info("Injected %s mesh-derived Prusa-style thumbnail block(s) into %s", len(sizes), gcode_path.name)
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
    blob = _read_gcode_head_bytes(gcode_path, scan_bytes)
    return _extract_largest_embedded_thumbnail_from_bytes(blob)


def _save_preview_resized_lanczos(
    img: Any,
    output_image_path: Path,
    cfg: PreviewImageConfig,
    *,
    source_label: str,
) -> bool:
    """
    Write preview at ``preview_image`` dimensions using Pillow LANCZOS (high quality for upscales).
    """
    try:
        from PIL import Image  # type: ignore[import-untyped]
    except ImportError:
        log.error("Pillow is not installed; cannot save preview for %s", output_image_path.name)
        return False

    native_w, native_h = int(img.width), int(img.height)
    tgt_w, tgt_h = int(cfg.width), int(cfg.height)
    rgb = img.convert("RGB")
    if (native_w, native_h) != (tgt_w, tgt_h):
        if native_w < tgt_w or native_h < tgt_h:
            log.info(
                "Upscaling native %dx%d thumbnail to %dx%d via Lanczos (%s)",
                native_w,
                native_h,
                tgt_w,
                tgt_h,
                source_label,
            )
        else:
            log.info(
                "Scaling native %dx%d thumbnail to %dx%d via Lanczos (%s)",
                native_w,
                native_h,
                tgt_w,
                tgt_h,
                source_label,
            )
        resized = rgb.resize((tgt_w, tgt_h), Image.Resampling.LANCZOS)
    else:
        resized = rgb

    output_image_path.parent.mkdir(parents=True, exist_ok=True)
    fmt = "PNG" if cfg.format.lower() == "png" else "JPEG"
    save_kwargs: dict = {"format": fmt}
    if fmt == "JPEG":
        save_kwargs["quality"] = int(cfg.jpeg_quality)
        save_kwargs["optimize"] = True
    resized.save(output_image_path, **save_kwargs)

    with Image.open(output_image_path) as verify_img:
        if verify_img.size != (tgt_w, tgt_h):
            log.error(
                "Preview image has invalid size for %s: got %sx%s expected %sx%s",
                output_image_path.name,
                verify_img.size[0],
                verify_img.size[1],
                tgt_w,
                tgt_h,
            )
            return False
    return True


def export_preview_image_from_gcode(
    gcode_path: Path,
    output_image_path: Path,
    cfg: PreviewImageConfig,
    scan_bytes: int,
    *,
    cfg_slice: BatchSliceConfig | None = None,
    emit_saved_preview_log: bool = True,
) -> bool:
    """
    Export a normalized preview image (PNG/JPG) from embedded G-code thumbnails
    (``; thumbnail begin WxH ...`` blocks). Pass ``cfg_slice`` to use a larger
    scan window and Orca-oriented logging for native previews.
    """
    if not cfg.enabled:
        return False

    try:
        from PIL import Image  # type: ignore[import-untyped]
    except ImportError:
        log.error("Pillow is not installed; cannot export preview image for %s", gcode_path.name)
        return False

    eff_scan = _preview_scan_byte_count(cfg_slice, scan_bytes)
    if not gcode_has_thumbnail(gcode_path, eff_scan):
        log.debug(
            "Skipping G-code thumbnail decode: no Prusa-style blocks in %s (Orca often omits without GL)",
            gcode_path.name,
        )
        return False
    raw_thumb = _extract_largest_embedded_thumbnail(gcode_path, eff_scan)
    if not raw_thumb:
        log.warning(
            "G-code matched thumbnail marker but largest block could not be decoded: %s",
            gcode_path.name,
        )
        return False

    try:
        img = Image.open(io.BytesIO(raw_thumb))
        img.load()
    except Exception as exc:
        log.warning("Failed to decode embedded thumbnail in %s: %s", gcode_path.name, exc)
        return False

    if not _save_preview_resized_lanczos(
        img,
        output_image_path,
        cfg,
        source_label="G-code embedded",
    ):
        return False

    if emit_saved_preview_log:
        if cfg_slice is not None:
            log.info("Saved preview image (native G-code thumbnail): %s", output_image_path.name)
        else:
            log.info("Saved preview image: %s", output_image_path.name)
    return True


def _pyrender_directional_pose(light_travel_dir_world: np.ndarray) -> np.ndarray:
    """Build node pose where local -Z aligns with ``light_travel_dir_world`` (OpenGL / pyrender)."""
    d = np.asarray(light_travel_dir_world, dtype=np.float64)
    d = d / (np.linalg.norm(d) + 1e-12)
    up = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    if abs(np.dot(d, up)) > 0.92:
        up = np.array([0.0, 1.0, 0.0], dtype=np.float64)
    zc = -d
    xc = np.cross(up, zc)
    xc = xc / (np.linalg.norm(xc) + 1e-12)
    yc = np.cross(zc, xc)
    pose = np.eye(4, dtype=np.float64)
    pose[:3, 0] = xc
    pose[:3, 1] = yc
    pose[:3, 2] = zc
    return pose


def _isometric_camera_unit(azimuth_deg: float, elevation_deg: float) -> np.ndarray:
    """Unit vector from origin toward camera: azimuth from +X, elevation from XY plane."""
    az = np.radians(azimuth_deg)
    el = np.radians(elevation_deg)
    v = np.array(
        [
            np.cos(el) * np.cos(az),
            np.cos(el) * np.sin(az),
            np.sin(el),
        ],
        dtype=np.float64,
    )
    return v / (np.linalg.norm(v) + 1e-12)


def _camera_distance_for_bbox_fill(
    bbox_radius: float,
    fovy: float,
    aspect: float,
    fill_fraction: float,
) -> float:
    """
    Perspective distance so an origin-centered sphere of radius ``bbox_radius`` subtends
    ~``fill_fraction`` of the shorter view axis (vertical FOV + horizontal check).

    ``fill_fraction=0.80`` ≈ **10% padding** on each side for a centered sphere.
    """
    r = max(float(bbox_radius), 1e-9)
    half_fill = 0.5 * min(0.98, max(0.2, fill_fraction))
    sin_v = np.sin(half_fill * fovy)
    d_v = r / max(1e-9, sin_v)
    half_h = np.arctan(max(1e-9, aspect) * np.tan(fovy * 0.5))
    sin_h = np.sin(half_fill * 2.0 * half_h)
    d_h = r / max(1e-9, sin_h) if sin_h > 1e-6 else d_v
    return float(max(d_v, d_h) * 1.04)


def _pyrender_rotate_unit(v: np.ndarray, axis: np.ndarray, angle_rad: float) -> np.ndarray:
    """Rodrigues: rotate unit vector ``v`` around ``axis`` (unit) by ``angle_rad``."""
    a = np.asarray(axis, dtype=np.float64)
    a = a / (np.linalg.norm(a) + 1e-12)
    x = np.asarray(v, dtype=np.float64)
    x = x / (np.linalg.norm(x) + 1e-12)
    cos_t = np.cos(angle_rad)
    sin_t = np.sin(angle_rad)
    return cos_t * x + sin_t * np.cross(a, x) + (1.0 - cos_t) * np.dot(a, x) * a


def _pyrender_supersample_sizes(cfg: PreviewImageConfig) -> list[tuple[int, int]]:
    """
    Internal render sizes: prefer **2048** on the long edge (marketing supersample), then 2×
    output, then native. Deduplicated, preserves aspect ratio.
    """
    w, h = int(cfg.width), int(cfg.height)
    if w < 1 or h < 1:
        return [(w, h)]
    candidates: list[tuple[int, int]] = []
    if w >= h:
        rw, rh = 2048, max(1, int(round(2048 * h / float(w))))
    else:
        rh = 2048
        rw = max(1, int(round(2048 * w / float(h))))
    if rw >= w * 2 and rh >= h * 2:
        candidates.append((rw, rh))
    candidates.append((w * 2, h * 2))
    candidates.append((w, h))
    seen: set[tuple[int, int]] = set()
    out: list[tuple[int, int]] = []
    for pair in candidates:
        if pair[0] < 1 or pair[1] < 1 or pair in seen:
            continue
        seen.add(pair)
        out.append(pair)
    return out


def _apply_pyrender_preview_postprocess(img: Any) -> Any:
    """Subtle unsharp mask + contrast after downscale (mobile-friendly pop)."""
    from PIL import ImageEnhance, ImageFilter  # type: ignore[import-untyped]

    sharp = img.filter(ImageFilter.UnsharpMask(radius=1.0, percent=115, threshold=2))
    return ImageEnhance.Contrast(sharp).enhance(1.05)


def export_preview_image_from_stl_pyrender(
    stl_path: Path,
    output_image_path: Path,
    cfg: PreviewImageConfig,
    *,
    max_faces: int = 100_000,
) -> bool:
    """
    Shaded mesh preview (PBR) using pyrender + Pyglet on DISPLAY (Xvfb + llvmpipe in Docker).

    Marketing-style setup: matte plastic MR (Fresnel is built into the metallic-roughness shader),
    warm key / cool fill / strong rim plus extra offset directionals for softer shading, **10%**
    frame padding via ``fill_fraction=0.80``, **bounding-box-centered** pivot, **2048**-edge
    internal supersample when possible, LANCZOS downscale, then mild Pillow unsharp + contrast.
    """
    if not cfg.enabled:
        return False

    try:
        import pyrender
        import trimesh
        from pyrender.material import MetallicRoughnessMaterial
    except ImportError:
        log.debug("pyrender/trimesh not installed; skipping shaded STL preview")
        return False

    try:
        loaded = trimesh.load(str(stl_path), force="mesh")
        if isinstance(loaded, trimesh.Scene):
            if not loaded.geometry:
                return False
            tm = trimesh.util.concatenate(tuple(loaded.geometry.values()))
        else:
            tm = loaded

        if not isinstance(tm, trimesh.Trimesh) or len(tm.faces) == 0:
            return False

        tm = tm.copy()
        tm.remove_unreferenced_vertices()
        if hasattr(tm, "fix_normals"):
            try:
                tm.fix_normals()
            except Exception:
                pass

        if len(tm.faces) > max_faces:
            step = max(1, len(tm.faces) // max_faces)
            keep = tm.faces[::step][:max_faces]
            tm = trimesh.Trimesh(vertices=tm.vertices, faces=keep, process=True)

        # Pivot on AABB center (stable framing; centroid can bias asymmetric meshes).
        bbox_lo, bbox_hi = tm.bounds
        center = 0.5 * (bbox_lo + bbox_hi)
        tm.apply_translation(-center)

        bbox_diag = float(np.linalg.norm(tm.bounds[1] - tm.bounds[0]))
        bbox_radius = 0.5 * bbox_diag
        extent = float(np.max(tm.extents))
        if extent < 1e-9:
            extent = 1.0
        bbox_radius = max(bbox_radius, extent * 0.5)

        # Premium matte-satin plastic: MR Fresnel is implicit; no metal (pure plastic).
        mat = MetallicRoughnessMaterial(
            baseColorFactor=[0.20, 0.34, 0.38, 1.0],
            metallicFactor=0.0,
            roughnessFactor=0.7,
            emissiveFactor=[0.0, 0.0, 0.0],
        )
        pr_mesh = pyrender.Mesh.from_trimesh(tm, material=mat, smooth=True)

        scene = pyrender.Scene(
            ambient_light=np.array([0.04, 0.042, 0.046], dtype=np.float32),
            bg_color=np.array([0, 0, 0, 255], dtype=np.uint8),
        )
        scene.add(pr_mesh)

        fovy = np.pi / 4.0
        aspect = cfg.width / float(max(1, cfg.height))
        # 80% angular fill ≈ 10% padding each side for a centered bounding sphere.
        dist = _camera_distance_for_bbox_fill(bbox_radius, fovy, aspect, fill_fraction=0.80)
        u_cam = _isometric_camera_unit(45.0, 35.0)
        eye = u_cam * dist
        target = np.zeros(3, dtype=np.float64)
        up_w = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        forward = target - eye
        forward = forward / (np.linalg.norm(forward) + 1e-12)
        if abs(np.dot(forward, up_w)) > 0.95:
            up_w = np.array([0.0, 1.0, 0.0], dtype=np.float64)
        zc = -forward
        xc = np.cross(up_w, zc)
        xc = xc / (np.linalg.norm(xc) + 1e-12)
        yc = np.cross(zc, xc)
        cam_pose = np.eye(4, dtype=np.float64)
        cam_pose[:3, 0] = xc
        cam_pose[:3, 1] = yc
        cam_pose[:3, 2] = zc
        cam_pose[:3, 3] = eye

        # Three-point + rim: warm key, cool fill, strong rim; extra offset directionals soften Terminator edges.
        key_travel = np.array([-0.72, -0.62, -0.88], dtype=np.float64)
        fill_travel = np.array([0.78, -0.42, -0.58], dtype=np.float64)
        rim_travel = -forward.astype(np.float64)

        scene.add(
            pyrender.DirectionalLight(color=np.array([1.0, 0.95, 0.86], dtype=np.float32), intensity=7.2),
            pose=_pyrender_directional_pose(key_travel),
        )
        scene.add(
            pyrender.DirectionalLight(color=np.array([0.58, 0.68, 0.98], dtype=np.float32), intensity=2.2),
            pose=_pyrender_directional_pose(fill_travel),
        )
        scene.add(
            pyrender.DirectionalLight(color=np.array([0.78, 0.88, 1.0], dtype=np.float32), intensity=8.0),
            pose=_pyrender_directional_pose(rim_travel),
        )

        def _ortho_axis(v: np.ndarray) -> np.ndarray:
            ax = np.cross(v, np.array([0.0, 0.0, 1.0], dtype=np.float64))
            if np.linalg.norm(ax) < 1e-3:
                ax = np.cross(v, np.array([0.0, 1.0, 0.0], dtype=np.float64))
            return ax / (np.linalg.norm(ax) + 1e-12)

        key_ax = _ortho_axis(key_travel)
        for da in (np.radians(3.5), np.radians(-3.5)):
            kt = _pyrender_rotate_unit(key_travel, key_ax, da)
            scene.add(
                pyrender.DirectionalLight(color=np.array([1.0, 0.94, 0.88], dtype=np.float32), intensity=1.15),
                pose=_pyrender_directional_pose(kt),
            )
        fill_ax = _ortho_axis(fill_travel)
        for da in (np.radians(5.0), np.radians(-5.0)):
            ft = _pyrender_rotate_unit(fill_travel, fill_ax, da)
            scene.add(
                pyrender.DirectionalLight(color=np.array([0.52, 0.62, 0.92], dtype=np.float32), intensity=0.95),
                pose=_pyrender_directional_pose(ft),
            )
        rim_ax = _ortho_axis(rim_travel)
        for da in (np.radians(6.0), np.radians(-6.0)):
            rt = _pyrender_rotate_unit(rim_travel, rim_ax, da)
            scene.add(
                pyrender.DirectionalLight(color=np.array([0.72, 0.82, 1.0], dtype=np.float32), intensity=2.0),
                pose=_pyrender_directional_pose(rt),
            )

        from PIL import Image  # type: ignore[import-untyped]

        color_rgba = None
        last_err: Exception | None = None
        internal_sizes = _pyrender_supersample_sizes(cfg)
        for idx, (rw, rh) in enumerate(internal_sizes):
            cam_node = None
            try:
                cam = pyrender.PerspectiveCamera(
                    yfov=fovy,
                    aspectRatio=rw / float(max(1, rh)),
                    znear=max(extent * 0.001, 1e-6),
                    zfar=extent * 50.0,
                )
                cam_node = scene.add(cam, pose=cam_pose)
                r = pyrender.OffscreenRenderer(viewport_width=rw, viewport_height=rh)
                try:
                    color_rgba, _depth = r.render(scene)
                finally:
                    r.delete()
                if rw > int(cfg.width) or rh > int(cfg.height):
                    log.debug(
                        "pyrender mesh preview: internal %dx%d → %dx%d (LANCZOS + Pillow polish); "
                        "pyrender MSAA when supported",
                        rw,
                        rh,
                        int(cfg.width),
                        int(cfg.height),
                    )
                break
            except Exception as exc:
                last_err = exc
                if idx + 1 < len(internal_sizes):
                    log.debug("pyrender render at %dx%d failed (%s); trying smaller buffer", rw, rh, exc)
            finally:
                if cam_node is not None:
                    try:
                        scene.remove_node(cam_node)
                    except Exception:
                        pass

        if color_rgba is None:
            raise last_err if last_err else RuntimeError("pyrender produced no image")

        img = Image.fromarray(color_rgba).convert("RGB")
        if img.width != int(cfg.width) or img.height != int(cfg.height):
            img = img.resize((int(cfg.width), int(cfg.height)), Image.Resampling.LANCZOS)
        img = _apply_pyrender_preview_postprocess(img)

        if not _save_preview_resized_lanczos(
            img,
            output_image_path,
            cfg,
            source_label="pyrender mesh",
        ):
            return False

        log.info("Saved mesh preview (shaded STL / pyrender): %s", output_image_path.name)
        return True
    except Exception as exc:
        log.warning("Shaded STL preview (pyrender) failed for %s: %s", stl_path.name, exc)
        return False


def export_preview_image_from_stl_matplotlib(
    stl_path: Path,
    output_image_path: Path,
    cfg: PreviewImageConfig,
    *,
    max_triangles: int = 12_000,
) -> bool:
    """
    Headless-safe preview when Orca cannot render plate thumbnails (GLFW/Wayland in Docker)
    and G-code has no embedded thumbnails. Renders an orthographic view of the mesh.
    """
    if not cfg.enabled:
        return False
    try:
        import matplotlib

        matplotlib.use("Agg")
        from matplotlib import pyplot as plt
        from mpl_toolkits.mplot3d.art3d import Poly3DCollection
        import numpy as np
        from stl import mesh as stl_mesh
    except ImportError:
        log.debug("matplotlib/numpy-stl not installed; skipping STL mesh preview fallback")
        return False

    try:
        mesh_data = stl_mesh.Mesh.from_file(str(stl_path))
    except Exception as exc:
        log.warning("Could not read STL for mesh preview %s: %s", stl_path.name, exc)
        return False

    vectors = mesh_data.vectors
    n = len(vectors)
    if n > max_triangles:
        step = max(1, n // max_triangles)
        vectors = vectors[::step][:max_triangles]
        log.debug("Subsampled STL for preview: %s triangles (was %s)", len(vectors), n)

    dpi = 100
    fig = plt.figure(figsize=(cfg.width / dpi, cfg.height / dpi), dpi=dpi)
    ax = fig.add_subplot(111, projection="3d")
    coll = Poly3DCollection(
        vectors,
        alpha=1.0,
        linewidths=0.08,
        edgecolor=(0.25, 0.25, 0.28),
        facecolor=(0.65, 0.67, 0.72),
    )
    ax.add_collection3d(coll)

    flat = vectors.reshape(-1, 3)
    mins = flat.min(axis=0)
    maxs = flat.max(axis=0)
    center = (mins + maxs) / 2.0
    max_range = float((maxs - mins).max()) / 2.0
    if max_range < 1e-9:
        max_range = 1.0

    ax.set_xlim(center[0] - max_range, center[0] + max_range)
    ax.set_ylim(center[1] - max_range, center[1] + max_range)
    ax.set_zlim(center[2] - max_range, center[2] + max_range)
    try:
        ax.set_proj_type("ortho")
        ax.set_box_aspect((1, 1, 1))
    except Exception:
        pass
    ax.view_init(elev=22, azim=46)
    ax.set_axis_off()

    output_image_path.parent.mkdir(parents=True, exist_ok=True)
    plt.subplots_adjust(left=0, right=1, bottom=0, top=1)
    plt.savefig(output_image_path, dpi=dpi, pad_inches=0.02, facecolor="0.94")
    plt.close(fig)

    try:
        from PIL import Image  # type: ignore[import-untyped]

        img = Image.open(output_image_path).convert("RGB")
        if not _save_preview_resized_lanczos(
            img,
            output_image_path,
            cfg,
            source_label="matplotlib mesh",
        ):
            return False
    except Exception as exc:
        log.warning("Could not normalize preview size for %s: %s", stl_path.name, exc)
        return False

    log.info("Saved mesh preview (matplotlib fallback): %s", output_image_path.name)
    return True


_PREFERRED_3MF_PREVIEW_PATHS: tuple[str, ...] = (
    "Metadata/plate_1.png",
    "Metadata/top_1.png",
    "Metadata/plate_no_light_1.png",
    # Some Orca / Bambu Studio builds use different names or casing:
    "metadata/plate_1.png",
    "Metadata/slicer_thumbnail.png",
    "Metadata/thumbnail.png",
)


def _read_preview_png_from_3mf(zf: zipfile.ZipFile) -> tuple[str, bytes] | None:
    """
    Find a plate/preview PNG inside a 3MF (ZIP). Tries known paths first, then any
    reasonably-sized PNG under a Metadata/ path (Orca versions differ).
    """
    names = zf.namelist()
    name_set = set(names)

    for path in _PREFERRED_3MF_PREVIEW_PATHS:
        if path in name_set:
            return path, zf.read(path)

    # Case-insensitive match for preferred basenames.
    lower_map = {n.replace("\\", "/").lower(): n for n in names}
    for path in _PREFERRED_3MF_PREVIEW_PATHS:
        key = path.replace("\\", "/").lower()
        if key in lower_map:
            n = lower_map[key]
            return n, zf.read(n)

    # Fallback: PNGs under Metadata/ — pick best-scored then largest.
    candidates: list[tuple[int, int, str, bytes]] = []
    for name in names:
        norm = name.replace("\\", "/")
        if not norm.lower().endswith(".png"):
            continue
        parts = norm.split("/")
        if len(parts) < 2:
            continue
        if parts[0].lower() != "metadata":
            continue
        try:
            data = zf.read(name)
        except OSError:
            continue
        if len(data) < 256:
            continue
        stem = Path(norm).stem.lower()
        score = 0
        if "plate" in stem:
            score += 20
        if "top" in stem:
            score += 15
        if "no_light" in stem or "nolight" in stem:
            score += 10
        if "thumb" in stem or "preview" in stem:
            score += 12
        if stem in {"plate_1", "top_1"}:
            score += 25
        candidates.append((score, len(data), name, data))

    if not candidates:
        # Some exports put previews outside Metadata/ — scan all PNG members.
        for name in names:
            if not name.lower().endswith(".png"):
                continue
            try:
                data = zf.read(name)
            except OSError:
                continue
            if len(data) < 500:
                continue
            norm = name.replace("\\", "/").lower()
            score = 0
            if "plate" in norm:
                score += 15
            if "top" in norm:
                score += 10
            if "thumb" in norm or "preview" in norm:
                score += 12
            if "metadata" in norm:
                score += 5
            candidates.append((score, len(data), name, data))

    if not candidates:
        return None
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best = candidates[0]
    log.debug("Using 3MF preview member %s (%d bytes, score=%s)", best[2], best[1], best[0])
    return best[2], best[3]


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

    raw_image: bytes | None = None
    picked_name: str | None = None
    try:
        with zipfile.ZipFile(tmp_3mf) as zf:
            found = _read_preview_png_from_3mf(zf)
            if found:
                picked_name, raw_image = found
    except Exception as exc:
        log.warning("Could not read temporary 3MF for %s: %s", stl_path.name, exc)
    finally:
        try:
            tmp_3mf.unlink(missing_ok=True)
        except OSError:
            pass

    if not raw_image:
        log.debug("No preview PNG inside 3MF for %s (headless GL often skips Orca plate render)", stl_path.name)
        return False
    if picked_name:
        log.debug("Preview PNG from 3MF member: %s", picked_name)

    try:
        img = Image.open(io.BytesIO(raw_image))
        img.load()
    except Exception as exc:
        log.warning("Failed to decode preview image from 3MF for %s: %s", stl_path.name, exc)
        return False

    if not _save_preview_resized_lanczos(
        img,
        output_image_path,
        cfg,
        source_label="3MF preview",
    ):
        return False

    log.info("Saved preview image: %s", output_image_path.name)
    return True
