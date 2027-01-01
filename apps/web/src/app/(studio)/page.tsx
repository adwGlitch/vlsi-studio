"use client";

import * as React from "react";
import Link from "next/link";
import type { DashboardSummary } from "@vlsi-studio/shared-types";
import {
  Badge,
  Button,
  EmptyState,
  ErrorBanner,
  LoadingState,
  Panel,
  StatusPill,
} from "@vlsi-studio/ui";
import { ArrowRight, FolderKanban, Plus, RefreshCw, Server, Terminal } from "lucide-react";
import { CreateProjectModal } from "@/components/CreateProjectModal";
import { apiClient } from "@/lib/api";
import { useStudioStore } from "@/lib/store";

const STATUS_ORDER = ["QUEUED", "CLAIMED", "RUNNING", "SUCCESS", "FAILED", "CANCELLED", "TIMEOUT"];

export default function DashboardPage() {
  const { user } = useStudioStore();
  const [summary, setSummary] = React.useState<DashboardSummary | null>(null);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [createOpen, setCreateOpen] = React.useState(false);

  const load = React.useCallback(async () => {
    setError(null);
    try {
      const data = await apiClient.dashboardSummary();
      setSummary(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load dashboard summary");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    load();
    const onWs = () => {
      load();
    };
    window.addEventListener("vlsi:ws-event", onWs);
    return () => window.removeEventListener("vlsi:ws-event", onWs);
  }, [load]);

  return (
    <div className="mx-auto max-w-7xl space-y-5">
      {/* Welcome header */}
      <div className="flex flex-wrap items-center justify-between gap-4 border-b border-[#1e2430] pb-4">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-[#f1f5f9]">
            Welcome back, {user?.full_name ?? "Engineer"}
          </h1>
          <p className="mt-0.5 text-xs text-[#7c879b]">
            Digital ASIC workspace overview — M1 foundation control plane with immutable revisions
            and hybrid workers.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="secondary" size="md" onClick={load}>
            <RefreshCw className="h-3.5 w-3.5" />
            Refresh
          </Button>
          <Button variant="primary" size="md" onClick={() => setCreateOpen(true)}>
            <Plus className="h-3.5 w-3.5" />
            New Project
          </Button>
        </div>
      </div>

      {error ? <ErrorBanner message={error} onRetry={load} /> : null}
      {loading && !summary ? <LoadingState label="Loading workspace telemetry..." /> : null}

      {summary ? (
        <>
          {/* KPI summary tiles */}
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <div className="rounded-[6px] border border-[#1e2430] bg-[#0f131a] p-4">
              <div className="font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                Projects
              </div>
              <div className="mt-1.5 text-2xl font-semibold tabular-nums text-[#f1f5f9]">
                {summary.total_projects}
              </div>
            </div>
            <div className="rounded-[6px] border border-[#1e2430] bg-[#0f131a] p-4">
              <div className="font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                Design Revisions
              </div>
              <div className="mt-1.5 text-2xl font-semibold tabular-nums text-[#f1f5f9]">
                {summary.total_revisions}
              </div>
            </div>
            <div className="rounded-[6px] border border-[#1e2430] bg-[#0f131a] p-4">
              <div className="font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                Total Executions
              </div>
              <div className="mt-1.5 text-2xl font-semibold tabular-nums text-[#f1f5f9]">
                {summary.total_jobs}
              </div>
            </div>
            <div className="rounded-[6px] border border-[#1e2430] bg-[#0f131a] p-4">
              <div className="font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                Workers Online
              </div>
              <div className="mt-1.5 text-2xl font-semibold tabular-nums text-[#f1f5f9]">
                {summary.workers_online}
                <span className="ml-1 text-sm font-normal text-[#64748b]">
                  / {summary.workers_total}
                </span>
              </div>
            </div>
          </div>

          {/* Job status summary */}
          <Panel
            title="Job Status Summary"
            subtitle="Lifecycle distribution across authorized projects"
          >
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-7">
              {STATUS_ORDER.map((status) => (
                <div
                  key={status}
                  className="rounded-[4px] border border-[#1e2430] bg-[#0a0d12] px-3 py-2"
                >
                  <StatusPill status={status} />
                  <div className="mt-2 font-mono text-lg font-semibold tabular-nums text-[#e2e8f0]">
                    {summary.jobs_by_status[status] ?? 0}
                  </div>
                </div>
              ))}
            </div>
          </Panel>

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
            {/* Recent projects */}
            <Panel
              className="xl:col-span-2"
              title="Recent Projects"
              actions={
                <Link
                  href="/projects"
                  className="inline-flex items-center gap-1 text-xs text-[#60a5fa] hover:underline"
                >
                  View all <ArrowRight className="h-3 w-3" />
                </Link>
              }
            >
              {summary.recent_projects.length === 0 ? (
                <EmptyState
                  icon={<FolderKanban className="h-6 w-6" />}
                  title="No projects yet"
                  description="Create your first digital ASIC project to manage immutable design revisions, source snapshots, and reference jobs."
                  action={
                    <Button size="sm" onClick={() => setCreateOpen(true)}>
                      <Plus className="h-3.5 w-3.5" /> Create Project
                    </Button>
                  }
                />
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full text-left text-xs">
                    <thead className="border-b border-[#1e2430] font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                      <tr>
                        <th className="py-2 pr-3">Project</th>
                        <th className="py-2 pr-3">Top Module</th>
                        <th className="py-2 pr-3">Revisions</th>
                        <th className="py-2 pr-3">Jobs</th>
                        <th className="py-2">Visibility</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#161c26]">
                      {summary.recent_projects.map((p) => (
                        <tr key={p.id} className="hover:bg-[#141923]/60">
                          <td className="py-2.5 pr-3">
                            <Link
                              href={`/projects/${p.id}`}
                              className="font-medium text-[#e2e8f0] hover:text-[#60a5fa]"
                            >
                              {p.name}
                            </Link>
                            <div className="font-mono text-[10px] text-[#64748b]">{p.slug}</div>
                          </td>
                          <td className="py-2.5 pr-3 font-mono text-[11px] text-[#94a3b8]">
                            {p.top_module ?? "—"}
                          </td>
                          <td className="py-2.5 pr-3 tabular-nums text-[#cbd5e1]">
                            {p.revision_count ?? 0}
                          </td>
                          <td className="py-2.5 pr-3 tabular-nums text-[#cbd5e1]">
                            {p.job_count ?? 0}
                          </td>
                          <td className="py-2.5">
                            <Badge tone={p.visibility === "PRIVATE" ? "amber" : "neutral"}>
                              {p.visibility}
                            </Badge>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Panel>

            {/* Worker availability */}
            <Panel
              title="Worker Availability"
              subtitle="Cloud & self-hosted outbound nodes"
              actions={
                <Link href="/settings" className="text-xs text-[#60a5fa] hover:underline">
                  Manage
                </Link>
              }
            >
              {summary.workers.length === 0 ? (
                <EmptyState
                  icon={<Server className="h-6 w-6" />}
                  title="No workers registered"
                  description="Provision a self-hosted outbound agent token in Settings or connect the cloud Celery worker."
                />
              ) : (
                <div className="space-y-2.5">
                  {summary.workers.map((w) => (
                    <div
                      key={w.id}
                      className="rounded-[4px] border border-[#1e2430] bg-[#0a0d12] p-3"
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="truncate text-xs font-medium text-[#e2e8f0]">
                          {w.name}
                        </span>
                        <StatusPill status={w.status} />
                      </div>
                      <div className="mt-1 flex items-center justify-between font-mono text-[10px] text-[#64748b]">
                        <span>{w.worker_type}</span>
                        <span>{w.hostname}</span>
                      </div>
                      {w.resources_json && "cpu_count_logical" in w.resources_json ? (
                        <div className="mt-1.5 font-mono text-[10px] text-[#94a3b8]">
                          CPU: {String(w.resources_json.cpu_count_logical)} · RAM free:{" "}
                          {String(w.resources_json.memory_available_mb ?? "?")} MB
                        </div>
                      ) : null}
                    </div>
                  ))}
                </div>
              )}
            </Panel>
          </div>

          {/* Recent executions */}
          <Panel
            title="Recent Executions"
            subtitle="Deterministic reference jobs (simulation, synthesis, verification & PnR scheduled M2+)"
          >
            {summary.recent_jobs.length === 0 ? (
              <EmptyState
                icon={<Terminal className="h-6 w-6" />}
                title="No job runs yet"
                description="Open a project, upload source files, seal a design revision, and submit a reference manifest_digest job."
              />
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-[#1e2430] font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                    <tr>
                      <th className="py-2 pr-3">Job ID</th>
                      <th className="py-2 pr-3">Type</th>
                      <th className="py-2 pr-3">Status</th>
                      <th className="py-2 pr-3">Retries</th>
                      <th className="py-2">Queued</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#161c26]">
                    {summary.recent_jobs.map((job) => (
                      <tr key={job.id} className="hover:bg-[#141923]/60">
                        <td className="py-2.5 pr-3 font-mono text-[11px]">
                          <Link
                            href={`/projects/${job.project_id}?tab=jobs&job=${job.id}`}
                            className="text-[#60a5fa] hover:underline"
                          >
                            {job.id.slice(0, 8)}...
                          </Link>
                        </td>
                        <td className="py-2.5 pr-3 font-mono text-[11px] text-[#cbd5e1]">
                          {job.job_type}
                        </td>
                        <td className="py-2.5 pr-3">
                          <StatusPill status={job.status} />
                        </td>
                        <td className="py-2.5 pr-3 tabular-nums text-[#94a3b8]">
                          {job.retry_count} / {job.max_retries}
                        </td>
                        <td className="py-2.5 font-mono text-[11px] text-[#64748b]">
                          {new Date(job.queued_at).toLocaleString()}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Panel>
        </>
      ) : null}

      <CreateProjectModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={() => {
          load();
        }}
      />
    </div>
  );
}
