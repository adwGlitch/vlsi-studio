"""Unified open-source EDA engine adapter interfaces."""

from vlsi_engines.base import (
    EngineAdapter,
    EngineCategory,
    EngineDescriptor,
    EngineExecutionRequest,
    EngineExecutionResult,
    EngineStatus,
)
from vlsi_engines.catalog import PLANNED_EDA_ENGINES, get_engine_catalog

__all__ = [
    "PLANNED_EDA_ENGINES",
    "EngineAdapter",
    "EngineCategory",
    "EngineDescriptor",
    "EngineExecutionRequest",
    "EngineExecutionResult",
    "EngineStatus",
    "get_engine_catalog",
]
