"""Cross-component integration tests: self-hosted agent + API + storage + WebSockets."""

from __future__ import annotations

import hashlib

import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from agent.config import AgentSettings
from agent.main import run_once
from agent.registration import register_agent


@pytest.mark.integration
def test_self_hosted_agent_end_to_end_and_websocket(isolated_env: dict[str, object]) -> None:
    app = isolated_env["app"]
    with TestClient(app) as client:  # type: ignore[arg-type]
        register_and_login(client, "lead@lab.edu", "Lab Lead")
        org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
        proj = client.post(
            "/api/v1/projects",
            json={"organization_id": org_id, "name": "Hybrid Lab Chip"},
            headers=CSRF_HEADERS,
        ).json()
        rev = client.post(
            f"/api/v1/projects/{proj['id']}/revisions",
            json={"label": "lab-r1"},
            headers=CSRF_HEADERS,
        ).json()
        src = b"module counter(input logic clk, output logic [3:0] q);\nendmodule\n"
        client.post(
            f"/api/v1/revisions/{rev['id']}/files",
            files={"file": ("counter.sv", src, "text/plain")},
            data={"relative_path": "rtl/counter.sv"},
            headers=CSRF_HEADERS,
        )
        client.post(f"/api/v1/revisions/{rev['id']}/seal", headers=CSRF_HEADERS)

        # Provision self-hosted worker token
        prov = client.post(
            "/api/v1/workers/provision",
            json={
                "organization_id": org_id,
                "name": "lab-node-01",
                "hostname": "lab-workstation.local",
                "supported_pdks_json": ["sky130_fd_sc_hd"],
            },
            headers=CSRF_HEADERS,
        )
        assert prov.status_code == 201
        worker_token = prov.json()["worker_token"]

        # Submit job targeting SELF_HOSTED workers
        job = client.post(
            "/api/v1/jobs",
            json={
                "project_id": proj["id"],
                "revision_id": rev["id"],
                "job_type": "REFERENCE",
                "target_worker_type": "SELF_HOSTED",
            },
            headers=CSRF_HEADERS,
        ).json()
        assert job["status"] == "QUEUED"

        # Run real self-hosted agent code over a separate un-cookied TestClient (outbound-only)
        settings = AgentSettings(
            api_url="http://testserver",
            worker_token=worker_token,
            worker_name="lab-node-01",
            execution_mode="restricted_local",
        )
        with TestClient(app) as agent_http:  # type: ignore[arg-type]
            reg = register_agent(agent_http, settings)
            assert reg["status"] == "ONLINE"
            assert reg["capabilities_json"]["inbound_ports_opened"] is False

            # Connect authenticated WebSocket to verify live status delivery
            with client.websocket_connect(f"/api/v1/ws/jobs/{job['id']}") as ws:
                ran = run_once(agent_http, settings)
                assert ran is True
                received = ws.receive_json()
                assert received["job_id"] == job["id"]

        final_job = client.get(f"/api/v1/jobs/{job['id']}").json()
        assert final_job["status"] == "SUCCESS"
        artifacts = client.get(f"/api/v1/jobs/{job['id']}/artifacts").json()
        assert len(artifacts) == 1
        dl = client.get(f"/api/v1/artifacts/{artifacts[0]['id']}/download")
        assert hashlib.sha256(dl.content).hexdigest() == artifacts[0]["sha256_hash"]


@pytest.mark.integration
def test_websocket_rejects_unauthenticated_connection(isolated_env: dict[str, object]) -> None:
    app = isolated_env["app"]
    with (
        TestClient(app) as client,  # type: ignore[arg-type]
        pytest.raises(WebSocketDisconnect),
        client.websocket_connect("/api/v1/ws/events"),
    ):
        pass
