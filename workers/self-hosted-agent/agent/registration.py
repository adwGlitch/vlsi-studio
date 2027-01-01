"""Worker resource probing, toolchain capability reporting, and control-plane registration."""

from __future__ import annotations

import platform
import shutil
from typing import Any

import httpx
import psutil

from agent.config import AgentSettings
from agent.security import build_auth_headers


def collect_system_resources() -> dict[str, Any]:
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(".")
    return {
        "cpu_count_logical": psutil.cpu_count(logical=True) or 1,
        "cpu_percent": psutil.cpu_percent(interval=0.0),
        "memory_total_mb": round(mem.total / (1024 * 1024)),
        "memory_available_mb": round(mem.available / (1024 * 1024)),
        "disk_free_gb": round(disk.free / (1024 * 1024 * 1024), 2),
        "platform": platform.system(),
        "architecture": platform.machine(),
    }


def detect_capabilities(settings: AgentSettings) -> dict[str, Any]:
    docker_cli = shutil.which("docker") is not None
    return {
        "execution_mode": settings.execution_mode,
        "docker_cli_present": docker_cli,
        "supported_job_types": ["REFERENCE"],
        "allowed_reference_tasks": ["manifest_digest"],
        "inbound_ports_opened": False,
        "private_pdks_local_only": True,
        "detected_eda_tools": {
            "yosys": shutil.which("yosys") is not None,
            "openroad": shutil.which("openroad") is not None,
            "iverilog": shutil.which("iverilog") is not None,
            "verilator": shutil.which("verilator") is not None,
            "klayout": shutil.which("klayout") is not None,
            "magic": shutil.which("magic") is not None,
            "sby": shutil.which("sby") is not None,
        },
    }


def register_agent(client: httpx.Client, settings: AgentSettings) -> dict[str, Any]:
    payload = {
        "name": settings.worker_name,
        "hostname": settings.hostname,
        "worker_type": "SELF_HOSTED",
        "version": settings.version,
        "capabilities_json": detect_capabilities(settings),
        "resources_json": collect_system_resources(),
        "supported_pdks_json": settings.local_pdks,
        "labels_json": settings.labels,
    }
    resp = client.post(
        f"{settings.api_base}/workers/register",
        json=payload,
        headers=build_auth_headers(settings.worker_token),
    )
    resp.raise_for_status()
    return resp.json()
