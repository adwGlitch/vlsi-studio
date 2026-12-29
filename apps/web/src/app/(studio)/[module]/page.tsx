import Link from "next/link";
import { notFound } from "next/navigation";
import { Badge, Button, Panel } from "@vlsi-studio/ui";
import { ArrowLeft, ExternalLink, Layers } from "lucide-react";
import { PLANNED_MODULE_MAP } from "@/lib/modules";

export default async function PlannedModulePage({
  params,
}: {
  params: Promise<{ module: string }>;
}) {
  const { module } = await params;
  const info = PLANNED_MODULE_MAP.get(module);
  if (!info) {
    notFound();
  }

  return (
    <div className="mx-auto max-w-4xl space-y-5">
      <div className="border-b border-[#1e2430] pb-4">
        <Link
          href="/"
          className="mb-2 inline-flex items-center gap-1 text-[11px] text-[#7c879b] hover:text-[#e2e8f0]"
        >
          <ArrowLeft className="h-3 w-3" /> Back to Dashboard
        </Link>
        <div className="flex flex-wrap items-center gap-2.5">
          <h1 className="text-lg font-semibold text-[#f1f5f9]">{info.label}</h1>
          <Badge tone="amber">Planned · {info.milestone}</Badge>
          <Badge tone="neutral">Not Executed in M1</Badge>
        </div>
        <p className="mt-1.5 max-w-2xl text-xs text-[#94a3b8]">{info.description}</p>
      </div>

      <Panel
        title="M1 Engineering Honesty Notice"
        subtitle="Foundation & infrastructure milestone boundary"
      >
        <p className="text-xs leading-relaxed text-[#cbd5e1]">
          This workbench is intentionally marked as a{" "}
          <strong className="text-[#fcd34d]">planned capability</strong> for Milestone{" "}
          <strong>{info.milestone}</strong>. Per VLSI Studio engineering standards, no simulated HDL
          execution, synthesis, timing, DRC/LVS, or layout output is mocked here. Underlying
          orchestration APIs, immutable revision snapshots, object storage, and hybrid worker
          contracts are already established in M1.
        </p>
        <div className="mt-4">
          <Link href="/projects">
            <Button size="sm" variant="secondary">
              Manage Active Projects & Revisions
            </Button>
          </Link>
        </div>
      </Panel>

      {info.engines && info.engines.length > 0 ? (
        <Panel
          title="Evaluated Open-Source Engine Adapters"
          subtitle="Pinned upstream releases invoked via isolated containers (no vendoring)"
        >
          <div className="space-y-2.5">
            {info.engines.map((engine) => (
              <div
                key={engine.name}
                className="flex flex-wrap items-start justify-between gap-2 rounded-[4px] border border-[#1e2430] bg-[#0a0d12] p-3"
              >
                <div>
                  <div className="flex items-center gap-2">
                    <span className="text-xs font-semibold text-[#f1f5f9]">{engine.name}</span>
                    <Badge tone="blue">{engine.license}</Badge>
                  </div>
                  <p className="mt-1 text-xs text-[#94a3b8]">{engine.role}</p>
                </div>
                <a
                  href={engine.repo}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1 font-mono text-[10px] text-[#60a5fa] hover:underline"
                >
                  Upstream <ExternalLink className="h-3 w-3" />
                </a>
              </div>
            ))}
          </div>
        </Panel>
      ) : null}

      {info.deliverables && info.deliverables.length > 0 ? (
        <Panel title={`Target Deliverables (${info.milestone})`}>
          <ul className="space-y-2 text-xs text-[#cbd5e1]">
            {info.deliverables.map((item) => (
              <li key={item} className="flex items-start gap-2">
                <Layers className="mt-0.5 h-3.5 w-3.5 shrink-0 text-[#3b82f6]" />
                <span>{item}</span>
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}
    </div>
  );
}
