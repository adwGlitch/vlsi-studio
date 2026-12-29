# workers/self-hosted-agent

Independent outbound-only execution agent for institutional / on-premise VLSI compute nodes.

- Opens **zero public inbound ports** — polls VLSI Studio control plane over HTTPS/HTTP outbound.
- Authenticates via a dedicated provisioned `X-Worker-Token` (never user cookies).
- Reports live CPU, RAM, disk, and detected EDA tool capabilities on registration & heartbeat.
- Keeps private/NDA PDKs local to the authorized self-hosted environment.
- Executes allowlisted reference tasks in hardened Docker containers (`--network none`, `--read-only`, `--cap-drop ALL`, memory/CPU/PID limits) or explicit `restricted_local` mode during local unit testing.
