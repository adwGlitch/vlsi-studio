# Open-Source EDA Tool Evaluation & Reuse Inventory

Per the VLSI Studio Open-Source Repository Reuse Directive, we evaluate and integrate mature open-source EDA tools rather than reinventing them. **None of these upstream tools are vendored into our source tree in M1.**

| Tool                       | Upstream Repository                                         | License (SPDX)                  | Integration Adapter Path          | Integration Mode                    | Target Milestone | Redistribution Notes                                                                                |
| -------------------------- | ----------------------------------------------------------- | ------------------------------- | --------------------------------- | ----------------------------------- | ---------------- | --------------------------------------------------------------------------------------------------- |
| **Yosys**                  | https://github.com/YosysHQ/yosys                            | `ISC`                           | `engines/synthesis/yosys`         | Container CLI / JSON netlist        | M2               | Permissive; retain copyright notices. Note commercial Tabby CAD Suite is separate.                  |
| **Icarus Verilog**         | https://github.com/steveicarus/iverilog                     | `GPL-2.0-or-later`              | `engines/simulation/icarus`       | Container CLI (`iverilog` / `vvp`)  | M2               | Run out-of-process in containers; do not statically link.                                           |
| **Verilator**              | https://github.com/verilator/verilator                      | `LGPL-3.0-only OR Artistic-2.0` | `engines/simulation/verilator`    | Container CLI (`verilator`)         | M2               | Dual-licensed; generated code templates are CC0.                                                    |
| **SymbiYosys**             | https://github.com/YosysHQ/symbiyosys                       | `ISC`                           | `engines/verification/symbiyosys` | Container CLI (`sby`)               | M3               | Verify licenses of bundled SMT solvers (Z3, Yices, Boolector) independently.                        |
| **OpenROAD**               | https://github.com/The-OpenROAD-Project/OpenROAD            | `BSD-3-Clause`                  | `engines/physical/openroad`       | Container CLI / Tcl scripts         | M4               | Core is BSD-3-Clause; inspect bundled OpenSTA/GLPK copyleft terms before binary redistribution.     |
| **OpenLane 2 / LibreLane** | https://github.com/chipfoundry/openlane2                    | `Apache-2.0` (`.nix` MIT)       | `engines/physical/openlane`       | Container CLI / Python flow API     | M4               | Upstream evolving toward FOSSi Foundation _LibreLane_; pin exact image tags/digests when activated. |
| **KLayout**                | https://github.com/KLayout/klayout                          | `GPL-2.0-or-later`              | `engines/layout/klayout`          | Container CLI / `pya` batch scripts | M5               | Invoke via isolated batch jobs; review upstream script carve-out before distribution.               |
| **Magic VLSI**             | https://github.com/RTimothyEdwards/magic                    | `BSD-3-Clause`                  | `engines/layout/magic`            | Container CLI / Tcl scripts         | M5               | Retain Berkeley copyright notices.                                                                  |
| **GTKWave** (formats)      | https://github.com/gtkwave/gtkwave                          | `GPL-2.0-only`                  | Format interoperability (VCD/FST) | File format only                    | M2               | Do not copy GPL viewer source; render standard VCD/FST in browser.                                  |
| **SkyWater SKY130 HD**     | https://github.com/google/skywater-pdk-libs-sky130_fd_sc_hd | `Apache-2.0`                    | PDK registry (`sky130_fd_sc_hd`)  | Read-only mounted PDK volume        | M4               | Open baseline; proprietary foundry PDKs stay local on self-hosted workers.                          |

## Original Development Boundary

VLSI Studio focuses original engineering investment on:

1. **VLSI-IR** (`core/vlsi-ir`) — unified canonical digital hardware representation.
2. **Unified Orchestration** (`apps/api`, `workers/*`) — reproducible hybrid cloud/self-hosted execution.
3. **Browser IDE & Visualization** (`apps/web`) — Monaco editing, React Flow schematics, waveform viewer, layout viewer.
4. **Custom Optimization & Analysis** (`core/logic-optimizer`, `core/analysis`).
5. **Silicon AI** — artifact-grounded engineering assistance.
