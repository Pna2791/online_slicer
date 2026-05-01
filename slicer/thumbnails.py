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


def export_preview_image_from_stl_pyrender(
    stl_path: Path,
    output_image_path: Path,
    cfg: PreviewImageConfig,
    *,
    max_faces: int = 100_000,
) -> bool:
    """
    Shaded mesh preview (PBR-style) using pyrender + Pyglet on DISPLAY (Xvfb in Docker).
    Matches CAD-style viewport renders: black background, directional lights, smooth normals.
    Falls back to matplotlib if pyrender is unavailable or rendering fails.
    """
    if not cfg.enabled:
        return False

    try:
        import numpy as np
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

        center = tm.centroid
        tm.apply_translation(-center)

        extent = float(np.max(tm.extents))
        if extent < 1e-9:
            extent = 1.0

        # Terracotta / CAD-style matte plastic (similar to Orca viewport).
        mat = MetallicRoughnessMaterial(
            baseColorFactor=[0.88, 0.36, 0.24, 1.0],
            metallicFactor=0.02,
            roughnessFactor=0.62,
        )
        pr_mesh = pyrender.Mesh.from_trimesh(tm, material=mat, smooth=True)

        scene = pyrender.Scene(
            ambient_light=np.array([0.12, 0.11, 0.10], dtype=np.float32),
            bg_color=np.array([0, 0, 0, 255], dtype=np.uint8),
        )
        scene.add(pr_mesh)

        # Key + fill directional lights (infinite).
        def _dir_pose(light_dir_world: np.ndarray) -> np.ndarray:
            """Node pose: local -Z is direction light travels (toward the scene)."""
            d = np.asarray(light_dir_world, dtype=np.float64)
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

        key_dir = np.array([0.45, 0.40, 0.80], dtype=np.float64)
        fill_dir = np.array([-0.55, -0.25, 0.80], dtype=np.float64)
        scene.add(
            pyrender.DirectionalLight(color=np.ones(3, dtype=np.float32), intensity=5.5),
            pose=_dir_pose(key_dir),
        )
        scene.add(
            pyrender.DirectionalLight(color=np.ones(3, dtype=np.float32) * 0.92, intensity=2.2),
            pose=_dir_pose(fill_dir),
        )

        fovy = np.pi / 4.0
        aspect = cfg.width / float(max(1, cfg.height))
        dist = (extent / 2.0) / max(1e-6, np.tan(fovy / 2.0)) * 1.22

        iso = np.array([1.0, 0.85, 0.65], dtype=np.float64)
        iso = iso / (np.linalg.norm(iso) + 1e-12)
        eye = iso * dist
        target = np.zeros(3, dtype=np.float64)
        up_w = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        if abs(np.dot((target - eye) / (np.linalg.norm(target - eye) + 1e-12), up_w)) > 0.95:
            up_w = np.array([0.0, 1.0, 0.0], dtype=np.float64)

        forward = target - eye
        forward = forward / (np.linalg.norm(forward) + 1e-12)
        zc = -forward
        xc = np.cross(up_w, zc)
        xc = xc / (np.linalg.norm(xc) + 1e-12)
        yc = np.cross(zc, xc)
        cam_pose = np.eye(4, dtype=np.float64)
        cam_pose[:3, 0] = xc
        cam_pose[:3, 1] = yc
        cam_pose[:3, 2] = zc
        cam_pose[:3, 3] = eye

        cam = pyrender.PerspectiveCamera(yfov=fovy, aspectRatio=aspect, znear=extent * 0.001, zfar=extent * 50.0)
        scene.add(cam, pose=cam_pose)

        r = pyrender.OffscreenRenderer(viewport_width=int(cfg.width), viewport_height=int(cfg.height))
        try:
            color_rgba, _depth = r.render(scene)
        finally:
            r.delete()

        from PIL import Image  # type: ignore[import-untyped]

        img = Image.fromarray(color_rgba).convert("RGB")
        if img.size != (cfg.width, cfg.height):
            img = img.resize((cfg.width, cfg.height), Image.Resampling.LANCZOS)

        output_image_path.parent.mkdir(parents=True, exist_ok=True)
        fmt = cfg.format.lower()
        if fmt == "png":
            img.save(output_image_path, format="PNG")
        else:
            img.save(
                output_image_path,
                format="JPEG",
                quality=int(cfg.jpeg_quality),
                optimize=True,
            )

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
        if img.size != (cfg.width, cfg.height):
            img = img.resize((cfg.width, cfg.height), Image.Resampling.LANCZOS)
        fmt = cfg.format.lower()
        if fmt == "png":
            img.save(output_image_path, format="PNG")
        else:
            img.save(
                output_image_path,
                format="JPEG",
                quality=int(cfg.jpeg_quality),
                optimize=True,
            )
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
        log.warning("No preview image found inside 3MF for %s", stl_path.name)
        return False
    if picked_name:
        log.debug("Preview PNG from 3MF member: %s", picked_name)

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
