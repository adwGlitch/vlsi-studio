# workers/common

Shared Python primitives used across `cloud-worker`, `reference-worker`, and `self-hosted-agent`:

- SHA-256 checksum calculation (bytes & streaming files)
- Strict workspace path confinement (`safe_join_within`)
- Credential/token log redaction (`redact_sensitive_text`)
- Reference task allowlist validation (no arbitrary shell commands)
