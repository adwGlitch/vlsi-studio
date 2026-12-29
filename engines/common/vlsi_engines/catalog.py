"""Catalog of planned open-source EDA integrations evaluated for VLSI Studio."""

from __future__ import annotations

from vlsi_engines.base import EngineCategory, EngineDescriptor

PLANNED_EDA_ENGINES: tuple[EngineDescriptor, ...] = (
    EngineDescriptor(
        engine_id="icarus",
        display_name="Icarus Verilog",
        category=EngineCategory.SIMULATION,
        upstream_repo="https://github.com/steveicarus/iverilog",
        license_spdx="GPL-2.0-or-later",
        integration_mode="container_cli",
        target_milestone="M2",
        notes="Event-driven Verilog simulation producing VCD/FST waveforms (GTKWave compatible).",
    ),
    EngineDescriptor(
        engine_id="verilator",
        display_name="Verilator",
        category=EngineCategory.SIMULATION,
        upstream_repo="https://github.com/verilator/verilator",
        license_spdx="LGPL-3.0-only OR Artistic-2.0",
        integration_mode="container_cli",
        target_milestone="M2",
        notes="Fast compiled Verilog/SystemVerilog simulation and static lint diagnostics.",
    ),
    EngineDescriptor(
        engine_id="yosys",
        display_name="Yosys",
        category=EngineCategory.SYNTHESIS,
        upstream_repo="https://github.com/YosysHQ/yosys",
        license_spdx="ISC",
        integration_mode="container_cli_json",
        target_milestone="M2",
        notes="RTL synthesis, technology mapping, and JSON netlist export feeding VLSI-IR.",
    ),
    EngineDescriptor(
        engine_id="symbiyosys",
        display_name="SymbiYosys",
        category=EngineCategory.VERIFICATION,
        upstream_repo="https://github.com/YosysHQ/symbiyosys",
        license_spdx="ISC",
        integration_mode="container_cli",
        target_milestone="M3",
        notes=(
            "Formal verification front-end using separately licensed SMT solvers "
            "(Z3/Yices/Boolector)."
        ),
    ),
    EngineDescriptor(
        engine_id="openroad",
        display_name="OpenROAD",
        category=EngineCategory.PHYSICAL,
        upstream_repo="https://github.com/The-OpenROAD-Project/OpenROAD",
        license_spdx="BSD-3-Clause",
        integration_mode="container_cli_tcl",
        target_milestone="M4",
        notes=(
            "Floorplanning, placement, CTS, routing, and OpenSTA timing; review bundled GPL deps."
        ),
    ),
    EngineDescriptor(
        engine_id="openlane",
        display_name="OpenLane 2 / LibreLane",
        category=EngineCategory.PHYSICAL,
        upstream_repo="https://github.com/chipfoundry/openlane2",
        license_spdx="Apache-2.0",
        integration_mode="container_cli_python",
        target_milestone="M4",
        notes=(
            "End-to-end RTL-to-GDSII orchestration flow (transitioning upstream toward LibreLane)."
        ),
    ),
    EngineDescriptor(
        engine_id="klayout",
        display_name="KLayout",
        category=EngineCategory.LAYOUT,
        upstream_repo="https://github.com/KLayout/klayout",
        license_spdx="GPL-2.0-or-later",
        integration_mode="container_cli_pya",
        target_milestone="M5",
        notes="GDSII/OASIS inspection, DRC scripts, and layer rendering via isolated batch jobs.",
    ),
    EngineDescriptor(
        engine_id="magic",
        display_name="Magic VLSI",
        category=EngineCategory.LAYOUT,
        upstream_repo="https://github.com/RTimothyEdwards/magic",
        license_spdx="BSD-3-Clause",
        integration_mode="container_cli_tcl",
        target_milestone="M5",
        notes="Open-source physical layout extraction, DRC, and LVS netlist extraction.",
    ),
)


def get_engine_catalog() -> list[dict[str, object]]:
    return [d.model_dump(mode="json") for d in PLANNED_EDA_ENGINES]
