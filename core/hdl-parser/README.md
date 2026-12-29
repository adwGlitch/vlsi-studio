# core/hdl-parser

Planned module boundary for lightweight HDL structural inspection, symbol indexing, and diagnostics bridging frontend Monaco Editor markers with upstream tools (**Verilator** lint / **Yosys** frontend).

- **M1 status:** Architectural boundary only (not yet implemented).
- **Policy:** Do not reimplement full SystemVerilog elaboration from scratch; delegate parsing/elaboration to pinned Verilator/Yosys releases.
