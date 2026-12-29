"""Standalone outbound-only self-hosted worker agent main loop."""

from __future__ import annotations

import logging
import signal
import time

import httpx

from agent.config import AgentSettings
from agent.heartbeat import send_heartbeat
from agent.job_executor import execute_claimed_job
from agent.polling import claim_job
from agent.registration import register_agent

logger = logging.getLogger("vlsi.self_hosted_agent")

_shutdown_requested = False


def _handle_signal(signum: int, _frame: object) -> None:
    global _shutdown_requested
    logger.info("Received signal %s; shutting down gracefully", signum)
    _shutdown_requested = True


def run_once(client: httpx.Client, settings: AgentSettings) -> bool:
    """Poll once and execute a claimed job if available. Returns True if a job ran."""
    claim = claim_job(client, settings)
    if claim is None:
        return False
    send_heartbeat(client, settings, status="BUSY")
    try:
        execute_claimed_job(client, settings, claim)
    finally:
        send_heartbeat(client, settings, status="ONLINE")
    return True


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )
    settings = AgentSettings()
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    with httpx.Client(
        timeout=settings.request_timeout_seconds, verify=settings.verify_tls
    ) as client:
        register_agent(client, settings)
        logger.info(
            "Registered self-hosted agent '%s' (mode=%s, outbound-only)",
            settings.worker_name,
            settings.execution_mode,
        )
        last_hb = time.monotonic()

        while not _shutdown_requested:
            now = time.monotonic()
            if now - last_hb >= settings.heartbeat_interval_seconds:
                try:
                    send_heartbeat(client, settings, status="ONLINE")
                    last_hb = now
                except Exception as exc:
                    logger.warning("Heartbeat failed: %s", type(exc).__name__)

            try:
                ran = run_once(client, settings)
                if ran:
                    continue
            except Exception as exc:
                logger.warning("Poll/execute cycle failed: %s", type(exc).__name__)

            time.sleep(settings.poll_interval_seconds)

        try:
            send_heartbeat(client, settings, status="OFFLINE")
        except Exception as exc:
            logger.debug("Final offline heartbeat failed: %s", type(exc).__name__)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
