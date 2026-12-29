"""Lightweight API latency baseline smoke test."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient


@pytest.mark.performance
def test_health_endpoint_latency_baseline(client: TestClient) -> None:
    start = time.perf_counter()
    for _ in range(25):
        res = client.get("/api/v1/health")
        assert res.status_code == 200
    avg_ms = ((time.perf_counter() - start) / 25) * 1000
    assert avg_ms < 100.0, f"Average health check latency too high: {avg_ms:.2f} ms"
