"""Configure application logging."""

from __future__ import annotations

import logging
import sys
from pathlib import Path


def setup_logging(level: str, log_file: Path | None) -> None:
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # PyOpenGL emits INFO when optional PyOpenGL_accelerate is missing; harmless for pyrender.
    logging.getLogger("OpenGL.acceleratesupport").setLevel(logging.WARNING)

    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    root.addHandler(stream)

    if log_file:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(fmt)
        root.addHandler(file_handler)
