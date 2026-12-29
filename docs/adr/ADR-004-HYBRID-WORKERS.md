# ADR-004: Hybrid Cloud & Self-Hosted Worker Execution

- **Status:** Accepted
- **Date:** 2026-12-29

## Context

Semiconductor teams often operate under strict foundry NDA restrictions where proprietary PDKs and sensitive RTL cannot leave on-premise servers or expose inbound network ports.

## Decision

Support two execution planes sharing identical job contracts and container isolation standards:

1. **Cloud workers (`workers/cloud-worker`)** consuming Celery queues from Redis.
2. **Self-hosted agents (`workers/self-hosted-agent`)** communicating outbound-only over HTTPS/HTTP polling authenticated via per-worker SHA-256-hashed `X-Worker-Token` credentials.

Self-hosted workers only claim jobs belonging to their own organization, keep private PDKs local, and execute tasks inside least-privilege containers (`--network none`, `--read-only`, `--cap-drop ALL`, memory/CPU/PID limits).

## Consequences

- Zero public inbound firewall rules required at universities or semiconductor labs.
- Organization isolation holds identically across both control-plane APIs and execution nodes.
