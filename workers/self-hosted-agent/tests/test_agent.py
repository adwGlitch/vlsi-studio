"""Unit tests for the self-hosted worker agent modules."""

from __future__ import annotations

import json
import threading
import time
from typing import Any

import httpx
import pytest

from agent import job_executor
from agent.artifact_uploader import upload_artifact
from agent.config import AgentSettings
from agent.container_manager import ContainerManager
from agent.job_executor import _compute_heartbeat_interval, execute_claimed_job
from agent.polling import download_job_file, post_job_event, update_job_status
from agent.registration import collect_system_resources, detect_capabilities
from agent.security import build_auth_headers, ensure_allowed_task, sanitize_log_line
from vlsi_worker_common.security import compute_bytes_sha256


def test_agent_auth_header_validation() -> None:
    with pytest.raises(ValueError):
        build_auth_headers("")
    assert build_auth_headers("wk_valid_token_123456") == {
        "X-Worker-Token": "wk_valid_token_123456"
    }


def test_agent_capabilities_and_resources() -> None:
    settings = AgentSettings(
        worker_token="wk_valid_token_123456", execution_mode="restricted_local"
    )
    res = collect_system_resources()
    assert res["cpu_count_logical"] >= 1
    assert res["memory_total_mb"] > 0
    caps = detect_capabilities(settings)
    assert caps["inbound_ports_opened"] is False
    assert caps["private_pdks_local_only"] is True
    assert "REFERENCE" in caps["supported_job_types"]


def test_agent_task_allowlist_and_uri_redaction() -> None:
    assert ensure_allowed_task(None) == "manifest_digest"
    with pytest.raises(ValueError):
        ensure_allowed_task("cat /etc/shadow")
    cleaned = sanitize_log_line(
        "api_key=mysecretvalue12345 connected "
        "postgresql+psycopg://worker:s3cr3tPass@pg.internal:5432/vlsi "
        "redis://:redisSecret@redis.internal:6379/0"
    )
    assert "mysecretvalue12345" not in cleaned
    assert "s3cr3tPass" not in cleaned
    assert "redisSecret" not in cleaned
    assert "postgresql+psycopg://worker:[REDACTED]@pg.internal:5432/vlsi" in cleaned
    assert "redis://:[REDACTED]@redis.internal:6379/0" in cleaned


def test_fencing_token_headers_in_polling_and_uploader() -> None:
    seen_headers: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append((request.url.path, dict(request.headers)))
        if request.url.path.endswith("/files/f1"):
            return httpx.Response(200, content=b"module top; endmodule\n")
        return httpx.Response(200, json={"ok": True})

    settings = AgentSettings(api_url="http://api.test", worker_token="wk_valid_token_123456")
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        data = download_job_file(client, settings, "job-1", "f1", fencing_token="fence-abc")
        assert data == b"module top; endmodule\n"
        post_job_event(client, settings, "job-1", message="hi", fencing_token="fence-abc")
        upload_artifact(
            client,
            settings,
            "job-1",
            filename="reference-report.json",
            content=b"{}",
            fencing_token="fence-abc",
        )
        update_job_status(client, settings, "job-1", status="RUNNING", fencing_token="fence-abc")
        update_job_status(client, settings, "job-1", status="SUCCESS", fencing_token=None)

    for _path, headers in seen_headers[:4]:
        assert headers.get("x-job-fencing-token") == "fence-abc"
        assert headers.get("x-worker-token") == "wk_valid_token_123456"
    assert "x-job-fencing-token" not in seen_headers[4][1]


def test_execute_claimed_job_forwards_fencing_token_and_runs_heartbeat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    src = b"module top;\nendmodule\n"
    sha = compute_bytes_sha256(src)
    recorded: list[tuple[str, str, dict[str, str], bytes]] = []
    hb_calls = 0
    hb_lock = threading.Lock()

    def main_handler(request: httpx.Request) -> httpx.Response:
        req_entry = (request.method, request.url.path, dict(request.headers), request.content)
        recorded.append(req_entry)
        if request.url.path.endswith("/files/file-1"):
            return httpx.Response(200, content=src)
        return httpx.Response(200, json={"status": "OK"})

    def hb_handler(request: httpx.Request) -> httpx.Response:
        nonlocal hb_calls
        assert request.url.path == "/api/v1/workers/heartbeat"
        assert request.headers.get("x-worker-token") == "wk_valid_token_123456"
        assert json.loads(request.content.decode("utf-8")) == {"status": "BUSY"}
        with hb_lock:
            hb_calls += 1
            if hb_calls == 1:
                raise httpx.ConnectError("transient network blip", request=request)
        return httpx.Response(200, json={"status": "BUSY"})

    real_client_cls = httpx.Client

    def make_hb_client(*args: Any, **kwargs: Any) -> httpx.Client:
        return real_client_cls(transport=httpx.MockTransport(hb_handler))

    assert _compute_heartbeat_interval(5) == 5.0
    assert _compute_heartbeat_interval(60) == 15.0
    assert _compute_heartbeat_interval(120) == 30.0
    assert _compute_heartbeat_interval(600) == 30.0

    monkeypatch.setattr(job_executor, "_compute_heartbeat_interval", lambda _timeout: 0.01)
    monkeypatch.setattr(job_executor.httpx, "Client", make_hb_client)

    orig_run = job_executor.run_manifest_digest

    def slow_run(**kwargs: Any) -> Any:
        time.sleep(0.08)
        res = orig_run(**kwargs)
        res.logs = ["", "   \n  ", *res.logs]
        return res

    monkeypatch.setattr(job_executor, "run_manifest_digest", slow_run)

    settings = AgentSettings(
        api_url="http://api.test",
        worker_token="  wk_valid_token_123456  ",
        execution_mode="restricted_local",
    )
    claim_payload = {
        "fencing_token": "fence-token-999",
        "job": {
            "id": "job-12345678",
            "revision_id": "rev-12345678",
            "job_type": "REFERENCE",
            "timeout_seconds": 60,
            "config_json": {"task_name": "manifest_digest"},
        },
        "manifest_hash": "mh123",
        "manifest_json": {
            "file_count": 1,
            "files": [{"relative_path": "rtl/top.v", "sha256_hash": sha}],
        },
        "files": [{"id": "file-1", "relative_path": "rtl/top.v"}],
    }

    with real_client_cls(transport=httpx.MockTransport(main_handler)) as client:
        resp = execute_claimed_job(client, settings, claim_payload)

    assert resp == {"status": "OK"}
    assert hb_calls >= 2
    active_threads = {t.name for t in threading.enumerate() if t.is_alive()}
    assert "vlsi-job-hb-job-1234" not in active_threads

    paths = [p for _m, p, _h, _b in recorded]
    assert "/api/v1/workers/jobs/job-12345678/status" in paths
    assert "/api/v1/workers/jobs/job-12345678/files/file-1" in paths
    assert "/api/v1/workers/jobs/job-12345678/events" in paths
    assert "/api/v1/workers/jobs/job-12345678/artifacts" in paths
    log_messages = [
        json.loads(body.decode("utf-8"))["message"]
        for _m, path, _h, body in recorded
        if path.endswith("/events")
    ]
    assert log_messages and all(bool(msg.strip()) for msg in log_messages)
    for _method, _path, headers, _body in recorded:
        assert headers.get("x-job-fencing-token") == "fence-token-999"


def test_execute_claimed_job_reports_failed_with_redacted_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[dict[str, Any]] = []
    statuses: list[tuple[dict[str, Any], dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/events"):
            events.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(201, json={"id": "ev-1"})
        if request.url.path.endswith("/status"):
            statuses.append((json.loads(request.content.decode("utf-8")), dict(request.headers)))
            return httpx.Response(200, json={"status": "FAILED"})
        return httpx.Response(200, content=b"data")

    def boom(**_kwargs: Any) -> Any:
        raise RuntimeError(
            "executor crashed talking to postgresql+psycopg://admin:topSecretPw@db:5432/app "
            "with token=leakyTok999 " + ("x" * 300)
        )

    monkeypatch.setattr(job_executor, "run_manifest_digest", boom)

    settings = AgentSettings(
        api_url="http://api.test",
        worker_token="wk_valid_token_123456",
        execution_mode="restricted_local",
    )
    claim_payload = {
        "fencing_token": "fence-fail-1",
        "job": {
            "id": "job-fail-1",
            "revision_id": "rev-1",
            "job_type": "REFERENCE",
            "timeout_seconds": 30,
            "config_json": {},
        },
        "manifest_hash": "mh",
        "manifest_json": {"files": []},
        "files": [],
    }

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        out = execute_claimed_job(client, settings, claim_payload)

    assert out == {"status": "FAILED"}
    assert len(events) == 1
    assert events[0]["level"] == "ERROR"
    assert "topSecretPw" not in events[0]["message"]
    assert "leakyTok999" not in events[0]["message"]
    assert len(statuses) == 2
    assert statuses[0][0]["status"] == "RUNNING"
    final_payload, final_headers = statuses[1]
    assert final_payload["status"] == "FAILED"
    assert final_payload["error_code"] == "REFERENCE_EXECUTION_FAILED"
    assert len(final_payload["error_message"]) <= 250
    assert "topSecretPw" not in final_payload["error_message"]
    assert "leakyTok999" not in final_payload["error_message"]
    assert final_headers.get("x-job-fencing-token") == "fence-fail-1"


def test_executor_and_container_manager_reject_duplicate_normalized_paths() -> None:
    statuses: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/status"):
            statuses.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"status": "FAILED"})
        if request.url.path.endswith("/events"):
            return httpx.Response(201, json={"id": "ev-1"})
        return httpx.Response(200, content=b"module a; endmodule\n")

    settings = AgentSettings(
        api_url="http://api.test",
        worker_token="wk_valid_token_123456",
        execution_mode="restricted_local",
    )
    claim_payload = {
        "fencing_token": "fence-dup-1",
        "job": {
            "id": "job-dup-1",
            "revision_id": "rev-1",
            "job_type": "REFERENCE",
            "timeout_seconds": 30,
            "config_json": {},
        },
        "manifest_hash": "mh",
        "manifest_json": {"files": []},
        "files": [
            {"id": "f1", "relative_path": "rtl/a.v"},
            {"id": "f2", "relative_path": "rtl//a.v"},
        ],
    }

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        execute_claimed_job(client, settings, claim_payload)

    assert statuses[-1]["status"] == "FAILED"
    assert statuses[-1]["error_code"] == "REFERENCE_EXECUTION_FAILED"
    assert "Duplicate normalized staged path" in statuses[-1]["error_message"]

    mgr = ContainerManager(image="vlsi-studio/reference-task:0.1.0-m1")
    with pytest.raises(ValueError, match="Duplicate normalized staged path"):
        mgr.run_reference_container(
            job_id="job-dup-1",
            revision_id="rev-1",
            manifest={"files": []},
            manifest_hash="mh",
            staged_files={"rtl/a.v": b"1", "rtl\\a.v": b"2"},
            task_name="manifest_digest",
        )
