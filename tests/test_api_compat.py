"""Regression tests for /v1 vs /api/slicer compatibility and preview 202 behavior."""

from __future__ import annotations

import importlib
import shutil
import uuid
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient

    import main

    with TestClient(main.app) as c:
        yield c


def test_post_api_slicer_rejects_non_stl(client):
    res = client.post(
        "/api/slicer",
        files={"file": ("model.txt", b"not stl", "text/plain")},
    )
    assert res.status_code == 400


def test_api_slicer_preview_unknown_job_404(client):
    jid = str(uuid.uuid4())
    for path in (f"/v1/preview/{jid}", f"/api/slicer/preview/{jid}"):
        res = client.get(path)
        assert res.status_code == 404, path


def test_api_slicer_processing_preview_returns_202(monkeypatch, tmp_path: Path):
    shutil.copy(REPO_ROOT / "config.docker.yaml", tmp_path / "config.docker.yaml")
    monkeypatch.setenv("BATCH_SLICE_ROOT", str(tmp_path))

    import main

    importlib.reload(main)
    from fastapi.testclient import TestClient

    jid = "550e8400-e29b-41d4-a716-446655440000"
    (tmp_path / "files" / "inputs" / "jobs" / jid).mkdir(parents=True)
    (tmp_path / "files" / "outputs" / "jobs" / jid).mkdir(parents=True)

    with TestClient(main.app) as client:
        for path in (f"/v1/preview/{jid}", f"/api/slicer/preview/{jid}"):
            res = client.get(path)
            assert res.status_code == 202, path
            body = res.json()
            assert body.get("status") == "processing"
            assert res.headers.get("retry-after") == "2"


def test_job_metadata_json_contains_expected_keys():
    from dataclasses import asdict

    from slicer.metadata import JobMetadata, ModelDimensions

    m = JobMetadata(
        filename="x.stl",
        timestamp="2026-05-01T00:00:00+00:00",
        filament_used_mm=123.4,
        filament_used_g=1.0,
        estimated_print_time="1h 0m 0s",
        model_dimensions=ModelDimensions(x_mm=10.0, y_mm=20.0, z_mm=3.5),
        file_size_bytes=100,
    )
    payload = asdict(m)
    assert "filament_used_mm" in payload
    assert payload["model_dimensions"]["x_mm"] == 10.0
    assert payload["estimated_print_time"].endswith("s")
