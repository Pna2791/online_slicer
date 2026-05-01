#!/usr/bin/env python3
"""
Sequential OrcaSlicer batch slicing for STL folders (macOS prototype / Linux 4GB target).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from slicer.config import BatchSliceConfig, ConfigError, load_config_file
from slicer.logging_setup import setup_logging
from slicer.runner import build_slice_command, list_stl_files, run_batch

log = logging.getLogger(__name__)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Batch-slice STL files with OrcaSlicer CLI (sequential, low memory).",
    )
    p.add_argument(
        "-c",
        "--config",
        type=Path,
        required=True,
        help="Path to YAML or JSON configuration file.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Print slice commands for each STL without executing OrcaSlicer.",
    )
    return p.parse_args(argv)


def _dry_run(cfg: BatchSliceConfig) -> int:
    cfg.validate(for_slice=False)
    stls = list_stl_files(cfg.input_dir)
    if not stls:
        log.error("No .stl files in %s", cfg.input_dir)
        return 2
    for stl in stls:
        cmd = build_slice_command(cfg, stl)
        print(" ", " ".join(cmd))
    log.info("Dry run: %d command(s) listed", len(stls))
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        cfg = load_config_file(args.config)
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    setup_logging(cfg.log_level, cfg.log_file)

    if args.dry_run:
        return _dry_run(cfg)

    try:
        return run_batch(cfg)
    except ConfigError as exc:
        log.error("%s", exc)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
