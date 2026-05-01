# OrcaSlicer batch STL slicer

Production-oriented helper to slice many STL files **one at a time** with the OrcaSlicer CLI, using `subprocess.run()` only (no parallelism). This keeps peak RAM lower on constrained hosts (for example Linux with 4GB RAM).

## Quick start

1. Create a virtual environment and install dependencies:

```bash
cd /path/to/slicer
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

2. Copy `config.example.yaml` to `config.yaml` and edit paths for your machine.

3. Run:

```bash
python batch_slice.py --config config.yaml
```

Dry-run (print commands only):

```bash
python batch_slice.py --config config.yaml --dry-run
```

## Exporting JSON profiles for `--load-settings`

OrcaSlicer’s CLI accepts `--load-settings` with one path or several paths separated by semicolons. This tool passes that through from your YAML `load_settings` list.

**From the OrcaSlicer GUI:**

1. Open **OrcaSlicer** and configure the presets you want (process, filament, printer/machine).
2. Export presets as JSON so the CLI can load them:
   - Use the preset / filament / printer panels and the export or “Open folder” flows documented in your OrcaSlicer version to locate preset files, or use **File → Export → Export Config Bundle** (wording varies slightly by version) to obtain a bundle or individual JSON files.
3. Point `load_settings` in `config.yaml` at the exported JSON file(s). If OrcaSlicer expects separate **process**, **filament**, and **machine** JSON files, list all of them under `load_settings` in the order you normally apply them in the GUI.

**Note:** Some OrcaSlicer builds have had CLI quirks with certain exported JSON types. If the slicer prints “unknown config type” or similar, try exporting a **config bundle** from the same version you use on the CLI, or reduce to the minimal set of JSON files that version accepts. Running `OrcaSlicer --help` on your binary shows the exact flags for that build.

## Linux (headless / thumbnails)

On Ubuntu/Debian, install a virtual framebuffer so OrcaSlicer can complete thumbnail-related code paths without a real GPU:

```bash
sudo apt-get update && sudo apt-get install -y xvfb
```

With `use_xvfb: auto`, the script wraps the slicer with `xvfb-run -a` when `xvfb-run` is on `PATH` and the OS is Linux.

## macOS (Apple Silicon)

Use the GUI binary path, for example:

`/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer`

`xvfb-run` is not used on macOS by default. If generated G-code still lacks thumbnails, enable `thumbnail_fallback` in the YAML to call an external tool (`external_command`) and/or let Pillow inject a small placeholder block at the top of the file.

## Layout

- `batch_slice.py` — CLI entry
- `slicer/config.py` — YAML/JSON configuration
- `slicer/runner.py` — command construction and sequential jobs
- `slicer/thumbnails.py` — thumbnail detection and optional post-processing
- `slicer/logging_setup.py` — logging configuration

## Requirements

- Python 3.10+
- OrcaSlicer binary compatible with your project files
- Linux: `xvfb` optional but recommended for thumbnails in headless setups
