"""Foundational, serializable data contracts for VLSI-IR.

NOTE: Milestone M1 establishes only the versioned schema boundary so future
HDL frontends (Yosys JSON / Verilator AST) and custom optimization passes share
a single typed intermediate representation. No parser or optimizer logic runs in M1.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class Direction(StrEnum):
    INPUT = "input"
    OUTPUT = "output"
    INOUT = "inout"


class Port(BaseModel):
    name: str
    direction: Direction
    width: int = Field(default=1, ge=1)
    attributes: dict[str, str] = Field(default_factory=dict)


class Net(BaseModel):
    name: str
    width: int = Field(default=1, ge=1)
    is_signed: bool = False


class CellInstance(BaseModel):
    name: str
    cell_type: str
    connections: dict[str, str] = Field(default_factory=dict)
    parameters: dict[str, str | int | float | bool] = Field(default_factory=dict)


class DesignModule(BaseModel):
    name: str
    ports: list[Port] = Field(default_factory=list)
    nets: list[Net] = Field(default_factory=list)
    cells: list[CellInstance] = Field(default_factory=list)
    metadata: dict[str, str] = Field(default_factory=dict)


class IrDocument(BaseModel):
    schema_version: str = "0.1.0-m1"
    top_module: str | None = None
    source_manifest_hash: str | None = None
    modules: list[DesignModule] = Field(default_factory=list)
