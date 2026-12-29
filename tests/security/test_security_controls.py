"""Security regression tests: tenant isolation, CSRF, traversal, oversize, command injection."""

from __future__ import annotations

import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient


@pytest.mark.security
def test_cross_tenant_isolation_and_csrf_and_malicious_inputs(client: TestClient) -> None:
    # Missing CSRF header on mutating endpoint rejected
    no_csrf = client.post(
        "/api/v1/auth/register",
        json={
            "email": "nocsrf@vlsi.example.com",
            "full_name": "No CSRF",
            "password": "StrongPass#2026",
        },
    )
    assert no_csrf.status_code == 403

    # Tenant A creates org, project, revision
    register_and_login(client, "tenant-a@vlsi.example.com", "Tenant A")
    org_a = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj_a = client.post(
        "/api/v1/projects",
        json={"organization_id": org_a, "name": "Secret Tapeout", "visibility": "PRIVATE"},
        headers=CSRF_HEADERS,
    ).json()
    rev_a = client.post(
        f"/api/v1/projects/{proj_a['id']}/revisions",
        json={"label": "rev-secret"},
        headers=CSRF_HEADERS,
    ).json()

    # Path traversal uploads rejected
    for bad_path in ("../etc/passwd", "/absolute/hack.sv", "rtl/../../escape.sv", "C:\\win.ini"):
        res = client.post(
            f"/api/v1/revisions/{rev_a['id']}/files",
            files={"file": ("x.sv", b"module x; endmodule\n", "text/plain")},
            data={"relative_path": bad_path},
            headers=CSRF_HEADERS,
        )
        assert res.status_code == 400, f"Expected 400 for {bad_path}, got {res.status_code}"

    # Empty upload rejected
    empty_res = client.post(
        f"/api/v1/revisions/{rev_a['id']}/files",
        files={"file": ("empty.sv", b"", "text/plain")},
        data={"relative_path": "rtl/empty.sv"},
        headers=CSRF_HEADERS,
    )
    assert empty_res.status_code == 400

    # Oversized upload rejected (>1 MiB test limit)
    big_res = client.post(
        f"/api/v1/revisions/{rev_a['id']}/files",
        files={"file": ("big.bin", b"A" * (1024 * 1024 + 10), "application/octet-stream")},
        data={"relative_path": "rtl/big.bin"},
        headers=CSRF_HEADERS,
    )
    assert big_res.status_code == 413

    client.post(f"/api/v1/revisions/{rev_a['id']}/seal", headers=CSRF_HEADERS)

    # Arbitrary shell command injection in job config rejected
    cmd_res = client.post(
        "/api/v1/jobs",
        json={
            "project_id": proj_a["id"],
            "revision_id": rev_a["id"],
            "job_type": "REFERENCE",
            "config_json": {"command": "whoami"},
        },
        headers=CSRF_HEADERS,
    )
    assert cmd_res.status_code == 400

    # Invalid worker token rejected
    bad_wk = client.post(
        "/api/v1/workers/heartbeat",
        json={"status": "ONLINE", "resources_json": {}},
        headers={"X-Worker-Token": "wk_invalid_token_xyz"},
    )
    assert bad_wk.status_code == 401

    # Switch to Tenant B
    client.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    register_and_login(client, "tenant-b@vlsi.example.com", "Tenant B")
    org_b = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj_b = client.post(
        "/api/v1/projects",
        json={"organization_id": org_b, "name": "Tenant B Project"},
        headers=CSRF_HEADERS,
    ).json()

    # Cross-tenant reads & job submission strictly rejected
    assert client.get(f"/api/v1/projects/{proj_a['id']}").status_code == 403
    assert client.get(f"/api/v1/revisions/{rev_a['id']}").status_code == 403
    assert client.get(f"/api/v1/organizations/{org_a}").status_code == 403
    cross_job = client.post(
        "/api/v1/jobs",
        json={"project_id": proj_b["id"], "revision_id": rev_a["id"], "job_type": "REFERENCE"},
        headers=CSRF_HEADERS,
    )
    assert cross_job.status_code == 403

    # Audit log never contains raw passwords
    logs = client.get(f"/api/v1/organizations/{org_b}/audit-logs").json()
    assert "StrongPass#2026" not in str(logs)
