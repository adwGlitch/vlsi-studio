# workers/reference-worker

Deterministic, harmless M1 reference task executor (`manifest_digest`).

- Validates sealed revision manifest and staged file SHA-256 digests inside a disposable workspace.
- Generates `reference-report.json` with deterministic checksums and counts.
- Never executes arbitrary shell commands or pretends to perform Verilog simulation or synthesis.
- Container runs non-root (`uid 10001`), read-only rootfs compatible, zero network access required.
