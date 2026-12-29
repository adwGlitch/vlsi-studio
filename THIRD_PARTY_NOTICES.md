# Third-Party Notices & Open-Source EDA Attribution

VLSI Studio integrates with mature, open-source Electronic Design Automation (EDA) tools and standard software libraries. None of the upstream EDA tool repositories are vendored into this source tree in Milestone M1; future milestone adapters invoke pinned, containerized upstream releases via documented CLI/API interfaces.

## Planned Open-Source EDA Engines (Adapter Boundaries in M1)

| Tool                                   | Upstream Repository                                         | License                                                   | Integration Mode                   | Commercial Redistribution Notes                                                     |
| -------------------------------------- | ----------------------------------------------------------- | --------------------------------------------------------- | ---------------------------------- | ----------------------------------------------------------------------------------- |
| Yosys                                  | https://github.com/YosysHQ/yosys                            | ISC                                                       | Container CLI / JSON netlist       | Permissive; retain copyright & license notice.                                      |
| OpenROAD                               | https://github.com/The-OpenROAD-Project/OpenROAD            | BSD-3-Clause (bundled deps vary; e.g. OpenSTA/GLPK GPLv3) | Container CLI / Tcl scripts        | Review copyleft deps before redistributing binary images.                           |
| Icarus Verilog                         | https://github.com/steveicarus/iverilog                     | GPLv2+                                                    | Container CLI (`iverilog` / `vvp`) | Invoked as isolated subprocess/container; do not statically link.                   |
| Verilator                              | https://github.com/verilator/verilator                      | LGPLv3 / Artistic-2.0                                     | Container CLI (`verilator`)        | Generated templates CC0; dual-licensed tool invoked via CLI.                        |
| OpenLane 2 / LibreLane                 | https://github.com/chipfoundry/openlane2                    | Apache-2.0 (`.nix` files MIT)                             | Container CLI / Python flow API    | Permissive flow wrapper; review underlying container tool licenses.                 |
| KLayout                                | https://github.com/KLayout/klayout                          | GPLv2+                                                    | Container CLI / Python API (`pya`) | Execute via separate process/container; verify script carve-out for redistribution. |
| Magic VLSI                             | https://github.com/RTimothyEdwards/magic                    | BSD-style (Berkeley)                                      | Container CLI / Tcl scripts        | Permissive; retain Berkeley copyright notices.                                      |
| SymbiYosys (SBY)                       | https://github.com/YosysHQ/symbiyosys                       | ISC                                                       | Container CLI (`sby`)              | Solver backends (Z3, Yices, Boolector) have separate licenses.                      |
| GTKWave (VCD/FST format compatibility) | https://github.com/gtkwave/gtkwave                          | GPLv2                                                     | Format compatibility only (M1+)    | Do not copy source; interoperate via standard VCD/FST formats.                      |
| SkyWater PDK (`sky130_fd_sc_hd`)       | https://github.com/google/skywater-pdk-libs-sky130_fd_sc_hd | Apache-2.0                                                | Read-only mounted PDK artifact     | Keep proprietary foundry PDKs local to authorized self-hosted workers.              |

_Note: Exact upstream release tags/digests are tracked in `docs/engineering/OPEN_SOURCE_EDA_INVENTORY.md` and pinned inside engine Dockerfiles as each adapter is activated in M2+._

## Core Application Libraries

Core runtime dependencies are pinned in:

- Python backend & workers: `apps/api/requirements.lock` / `apps/api/pyproject.toml`
- Node/TypeScript workspace: `pnpm-lock.yaml` / `package.json`

Run CI dependency audits (`pip-audit`, `pnpm audit`, and Trivy filesystem/image scans in `.github/workflows/security.yml`) before each release to verify dependency compliance.
