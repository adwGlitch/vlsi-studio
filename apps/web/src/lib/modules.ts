export interface StudioNavItem {
  slug: string;
  href: string;
  label: string;
  shortLabel: string;
  status: "active" | "planned";
  milestone: string;
  description: string;
  icon:
    | "layout-dashboard"
    | "folder-kanban"
    | "file-code-2"
    | "git-branch"
    | "activity"
    | "shield-check"
    | "cpu"
    | "grid-3x3"
    | "layers"
    | "bar-chart-3"
    | "sparkles"
    | "settings";
  engines?: Array<{ name: string; repo: string; license: string; role: string }>;
  deliverables?: string[];
}

export const STUDIO_NAV_ITEMS: StudioNavItem[] = [
  {
    slug: "dashboard",
    href: "/",
    label: "Dashboard",
    shortLabel: "Dashboard",
    status: "active",
    milestone: "M1",
    description:
      "Workspace summary, recent projects, execution telemetry, and worker fleet availability.",
    icon: "layout-dashboard",
  },
  {
    slug: "projects",
    href: "/projects",
    label: "Projects",
    shortLabel: "Projects",
    status: "active",
    milestone: "M1",
    description:
      "Digital ASIC projects, immutable sealed design revisions, file explorer, and reference jobs.",
    icon: "folder-kanban",
  },
  {
    slug: "rtl-studio",
    href: "/rtl-studio",
    label: "RTL Design Studio",
    shortLabel: "RTL Studio",
    status: "planned",
    milestone: "M2",
    description:
      "Multi-file Verilog/SystemVerilog authoring IDE backed by Monaco Editor and Verilator lint diagnostics.",
    icon: "file-code-2",
    engines: [
      {
        name: "Verilator (lint mode)",
        repo: "https://github.com/verilator/verilator",
        license: "LGPL-3.0 OR Artistic-2.0",
        role: "Fast syntax & static SystemVerilog diagnostics",
      },
    ],
    deliverables: [
      "Editable revision drafts with branching & diff inspection",
      "Real-time Verilator lint markers surfaced directly in Monaco",
      "Project hierarchy tree extracted from elaborated modules",
    ],
  },
  {
    slug: "circuit-designer",
    href: "/circuit-designer",
    label: "Circuit Designer",
    shortLabel: "Circuits",
    status: "planned",
    milestone: "M2",
    description:
      "Interactive schematic & RTL block-diagram canvas powered by React Flow and VLSI-IR.",
    icon: "git-branch",
    engines: [
      {
        name: "VLSI-IR (original)",
        repo: "https://github.com/adwGlitch/vlsi-studio",
        license: "Apache-2.0",
        role: "Canonical netlist & schematic graph representation",
      },
      {
        name: "Yosys JSON export",
        repo: "https://github.com/YosysHQ/yosys",
        license: "ISC",
        role: "Elaborated gate/cell connectivity import",
      },
    ],
    deliverables: [
      "Hierarchical schematic pan/zoom built on @xyflow/react",
      "Bidirectional cross-probing with RTL source lines",
      "Net & bus tracing backed by VLSI-IR",
    ],
  },
  {
    slug: "simulation",
    href: "/simulation",
    label: "Simulation",
    shortLabel: "Simulation",
    status: "planned",
    milestone: "M2",
    description:
      "Containerized functional simulation jobs generating VCD/FST waveforms viewable in-browser.",
    icon: "activity",
    engines: [
      {
        name: "Icarus Verilog",
        repo: "https://github.com/steveicarus/iverilog",
        license: "GPL-2.0-or-later",
        role: "Event-driven Verilog simulation (iverilog / vvp)",
      },
      {
        name: "Verilator",
        repo: "https://github.com/verilator/verilator",
        license: "LGPL-3.0 OR Artistic-2.0",
        role: "High-speed compiled C++ simulation",
      },
      {
        name: "GTKWave VCD/FST format",
        repo: "https://github.com/gtkwave/gtkwave",
        license: "GPL-2.0",
        role: "Standard waveform format interoperability",
      },
    ],
    deliverables: [
      "Reproducible testbench execution on sealed revisions",
      "Streaming simulation logs via WebSocket",
      "Browser-native VCD/FST waveform viewer",
    ],
  },
  {
    slug: "verification",
    href: "/verification",
    label: "Verification",
    shortLabel: "Verification",
    status: "planned",
    milestone: "M3",
    description: "Formal property checking, assertion runs, and regression suite tracking.",
    icon: "shield-check",
    engines: [
      {
        name: "SymbiYosys (SBY)",
        repo: "https://github.com/YosysHQ/symbiyosys",
        license: "ISC",
        role: "Formal hardware verification front-end",
      },
    ],
    deliverables: [
      "Bounded model checking (BMC) and k-induction jobs",
      "Counterexample waveform artifact linkage",
      "Coverage & regression pass/fail dashboards",
    ],
  },
  {
    slug: "synthesis",
    href: "/synthesis",
    label: "Synthesis",
    shortLabel: "Synthesis",
    status: "planned",
    milestone: "M2-M3",
    description:
      "RTL synthesis, technology mapping to SKY130/private PDKs, and custom VLSI-IR optimization.",
    icon: "cpu",
    engines: [
      {
        name: "Yosys",
        repo: "https://github.com/YosysHQ/yosys",
        license: "ISC",
        role: "RTL synthesis and standard-cell mapping",
      },
    ],
    deliverables: [
      "Mapped netlist & cell-area statistics artifacts",
      "Original VLSI-IR logic optimization experiments",
      "Side-by-side revision QoR comparisons",
    ],
  },
  {
    slug: "physical-design",
    href: "/physical-design",
    label: "Physical Design",
    shortLabel: "Physical",
    status: "planned",
    milestone: "M4",
    description:
      "Automated RTL-to-GDSII flows: floorplanning, placement, CTS, routing, and signoff staging.",
    icon: "grid-3x3",
    engines: [
      {
        name: "OpenROAD",
        repo: "https://github.com/The-OpenROAD-Project/OpenROAD",
        license: "BSD-3-Clause",
        role: "Floorplan, placement, CTS, routing, and OpenSTA timing",
      },
      {
        name: "OpenLane 2 / LibreLane",
        repo: "https://github.com/chipfoundry/openlane2",
        license: "Apache-2.0",
        role: "End-to-end automated ASIC implementation pipeline",
      },
    ],
    deliverables: [
      "Floorplan & die-utilization configuration editor",
      "Stage-by-stage OpenROAD/LibreLane job execution",
      "Private/NDA PDK execution pinned to self-hosted agents",
    ],
  },
  {
    slug: "layout-studio",
    href: "/layout-studio",
    label: "Layout Studio",
    shortLabel: "Layout",
    status: "planned",
    milestone: "M5",
    description:
      "GDSII/OASIS physical layout inspection, DRC/LVS violation review, and WebGL/Three.js visualization.",
    icon: "layers",
    engines: [
      {
        name: "KLayout",
        repo: "https://github.com/KLayout/klayout",
        license: "GPL-2.0-or-later",
        role: "GDSII/OASIS batch inspection & DRC reporting",
      },
      {
        name: "Magic VLSI",
        repo: "https://github.com/RTimothyEdwards/magic",
        license: "BSD-3-Clause",
        role: "DRC rule checks & LVS netlist extraction",
      },
    ],
    deliverables: [
      "Layer-stack viewer built on Three.js/WebGL",
      "DRC/LVS marker overlay tied to KLayout/Magic artifacts",
      "Read-only GDSII/OASIS archive checksum verification",
    ],
  },
  {
    slug: "analysis-center",
    href: "/analysis-center",
    label: "Analysis Center",
    shortLabel: "Analysis",
    status: "planned",
    milestone: "M4-M5",
    description: "Unified timing (STA), power, area, and congestion diagnostics across toolchains.",
    icon: "bar-chart-3",
    engines: [
      {
        name: "VLSI Studio Analysis Core",
        repo: "https://github.com/adwGlitch/vlsi-studio",
        license: "Apache-2.0",
        role: "Normalized QoR, slack, power, and regression analytics",
      },
    ],
    deliverables: [
      "Critical path & WNS/TNS histograms",
      "Revision-to-revision power/area trend tracking",
      "Bottleneck correlation across synthesis and PnR",
    ],
  },
  {
    slug: "silicon-ai",
    href: "/silicon-ai",
    label: "Silicon AI",
    shortLabel: "Silicon AI",
    status: "planned",
    milestone: "M6",
    description:
      "Grounded AI-assisted engineering: timing triage, constraint drafting, and flow-parameter tuning.",
    icon: "sparkles",
    deliverables: [
      "Artifact-grounded failure explanation (no hallucinated metrics)",
      "SDC/RTL review suggestions with diff preview",
      "Reproducible optimization sweeps over pinned revisions",
    ],
  },
  {
    slug: "settings",
    href: "/settings",
    label: "Settings",
    shortLabel: "Settings",
    status: "active",
    milestone: "M1",
    description:
      "User profile, organizations & RBAC members, self-hosted worker tokens, PDKs, audit logs, and health.",
    icon: "settings",
  },
];

export const PLANNED_MODULE_MAP = new Map<string, StudioNavItem>(
  STUDIO_NAV_ITEMS.filter((i) => i.status === "planned").map((i) => [i.slug, i]),
);
