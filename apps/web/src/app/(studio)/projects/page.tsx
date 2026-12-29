"use client";

import * as React from "react";
import Link from "next/link";
import type { Project } from "@vlsi-studio/shared-types";
import {
  Badge,
  Button,
  EmptyState,
  ErrorBanner,
  Input,
  LoadingState,
  Panel,
} from "@vlsi-studio/ui";
import { FolderKanban, Plus, Search, Trash2 } from "lucide-react";
import { CreateProjectModal } from "@/components/CreateProjectModal";
import { apiClient } from "@/lib/api";

export default function ProjectsPage() {
  const [projects, setProjects] = React.useState<Project[]>([]);
  const [total, setTotal] = React.useState(0);
  const [search, setSearch] = React.useState("");
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);
  const [createOpen, setCreateOpen] = React.useState(false);

  const load = React.useCallback(async (query?: string) => {
    setError(null);
    setLoading(true);
    try {
      const page = await apiClient.listProjects({
        search: query?.trim() || undefined,
        page: 1,
        page_size: 50,
      });
      setProjects(page.items);
      setTotal(page.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to list projects");
    } finally {
      setLoading(false);
    }
  }, []);

  React.useEffect(() => {
    load();
  }, [load]);

  const handleDelete = async (project: Project) => {
    if (!window.confirm(`Delete project "${project.name}" and its revisions/artifacts?`)) return;
    try {
      await apiClient.deleteProject(project.id);
      load(search);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Delete failed");
    }
  };

  return (
    <div className="mx-auto max-w-7xl space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1e2430] pb-4">
        <div>
          <h1 className="text-lg font-semibold tracking-tight text-[#f1f5f9]">Projects</h1>
          <p className="mt-0.5 text-xs text-[#7c879b]">
            {total} authorized digital ASIC project{total === 1 ? "" : "s"}.
          </p>
        </div>
        <Button onClick={() => setCreateOpen(true)}>
          <Plus className="h-3.5 w-3.5" /> New Project
        </Button>
      </div>

      <form
        onSubmit={(e) => {
          e.preventDefault();
          load(search);
        }}
        className="flex max-w-md items-center gap-2"
      >
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-[#64748b]" />
          <Input
            className="pl-8"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search by project name or slug..."
          />
        </div>
        <Button type="submit" variant="secondary">
          Filter
        </Button>
      </form>

      {error ? <ErrorBanner message={error} onRetry={() => load(search)} /> : null}
      {loading ? <LoadingState label="Fetching authorized projects..." /> : null}

      {!loading && projects.length === 0 ? (
        <EmptyState
          icon={<FolderKanban className="h-6 w-6" />}
          title="No matching projects"
          description="Create a project to begin tracking immutable RTL revisions, checksums, and job executions."
          action={
            <Button onClick={() => setCreateOpen(true)}>
              <Plus className="h-3.5 w-3.5" /> Create Project
            </Button>
          }
        />
      ) : null}

      {!loading && projects.length > 0 ? (
        <Panel>
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-[#1e2430] font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                <tr>
                  <th className="py-2 pr-3">Name</th>
                  <th className="py-2 pr-3">Top Module</th>
                  <th className="py-2 pr-3">Revisions</th>
                  <th className="py-2 pr-3">Jobs</th>
                  <th className="py-2 pr-3">Visibility</th>
                  <th className="py-2 pr-3">Role</th>
                  <th className="py-2 text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#161c26]">
                {projects.map((p) => (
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
                    <td className="py-2.5 pr-3 tabular-nums">{p.revision_count ?? 0}</td>
                    <td className="py-2.5 pr-3 tabular-nums">{p.job_count ?? 0}</td>
                    <td className="py-2.5 pr-3">
                      <Badge tone={p.visibility === "PRIVATE" ? "amber" : "neutral"}>
                        {p.visibility}
                      </Badge>
                    </td>
                    <td className="py-2.5 pr-3">
                      <Badge tone="blue">{p.my_role ?? "VIEWER"}</Badge>
                    </td>
                    <td className="py-2.5 text-right">
                      <div className="inline-flex items-center gap-1.5">
                        <Link href={`/projects/${p.id}`}>
                          <Button size="sm" variant="secondary">
                            Open
                          </Button>
                        </Link>
                        {p.my_role === "OWNER" || p.my_role === "ADMIN" ? (
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => handleDelete(p)}
                            aria-label={`Delete ${p.name}`}
                          >
                            <Trash2 className="h-3.5 w-3.5 text-[#f87171]" />
                          </Button>
                        ) : null}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Panel>
      ) : null}

      <CreateProjectModal
        open={createOpen}
        onClose={() => setCreateOpen(false)}
        onCreated={() => load(search)}
      />
    </div>
  );
}
