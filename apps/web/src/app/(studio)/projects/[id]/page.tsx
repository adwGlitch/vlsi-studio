"use client";

import * as React from "react";
import Link from "next/link";
import { useParams, useSearchParams } from "next/navigation";
import type {
  Artifact,
  DesignRevision,
  EdaJob,
  JobEvent,
  JobType,
  Project,
  SourceFile,
} from "@vlsi-studio/shared-types";
import {
  Badge,
  Button,
  EmptyState,
  ErrorBanner,
  Input,
  LoadingState,
  Modal,
  Panel,
  Select,
  StatusPill,
  Textarea,
} from "@vlsi-studio/ui";
import { ArrowLeft, Download, FileCode2, Lock, Play, Plus, StopCircle, Upload } from "lucide-react";
import { CodeViewer } from "@/components/CodeViewer";
import { apiClient } from "@/lib/api";

export default function ProjectDetailPage() {
  const params = useParams<{ id: string }>();
  const searchParams = useSearchParams();
  const projectId = params.id;

  const [tab, setTab] = React.useState<"revisions" | "jobs">(
    searchParams.get("tab") === "jobs" ? "jobs" : "revisions",
  );
  const [project, setProject] = React.useState<Project | null>(null);
  const [revisions, setRevisions] = React.useState<DesignRevision[]>([]);
  const [selectedRevId, setSelectedRevId] = React.useState<string | null>(null);
  const [files, setFiles] = React.useState<SourceFile[]>([]);
  const [selectedFile, setSelectedFile] = React.useState<SourceFile | null>(null);
  const [fileContent, setFileContent] = React.useState<string>("");
  const [fileLoading, setFileLoading] = React.useState(false);

  const [jobs, setJobs] = React.useState<EdaJob[]>([]);
  const [selectedJobId, setSelectedJobId] = React.useState<string | null>(searchParams.get("job"));
  const [jobEvents, setJobEvents] = React.useState<JobEvent[]>([]);
  const [jobArtifacts, setJobArtifacts] = React.useState<Artifact[]>([]);
  const [artifactPreview, setArtifactPreview] = React.useState<{
    name: string;
    content: string;
    sha256: string;
  } | null>(null);

  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  // Modals / forms
  const [revModalOpen, setRevModalOpen] = React.useState(false);
  const [revLabel, setRevLabel] = React.useState("");
  const [revDesc, setRevDesc] = React.useState("");
  const [relativePath, setRelativePath] = React.useState("");
  const [uploadBusy, setUploadBusy] = React.useState(false);
  const [jobType, setJobType] = React.useState<JobType>("REFERENCE");
  const [targetWorkerType, setTargetWorkerType] = React.useState<"" | "CLOUD" | "SELF_HOSTED">("");
  const [jobBusy, setJobBusy] = React.useState(false);

  const selectedRev = revisions.find((r) => r.id === selectedRevId) ?? null;
  const selectedJob = jobs.find((j) => j.id === selectedJobId) ?? null;

  const loadCore = React.useCallback(async () => {
    setError(null);
    try {
      const [proj, revPage, jobPage] = await Promise.all([
        apiClient.getProject(projectId),
        apiClient.listRevisions(projectId, 1, 50),
        apiClient.listJobs({ project_id: projectId, page: 1, page_size: 50 }),
      ]);
      setProject(proj);
      setRevisions(revPage.items);
      setJobs(jobPage.items);
      setSelectedRevId((cur) =>
        cur && revPage.items.some((r) => r.id === cur) ? cur : (revPage.items[0]?.id ?? null),
      );
      setSelectedJobId((cur) =>
        cur && jobPage.items.some((j) => j.id === cur) ? cur : (jobPage.items[0]?.id ?? null),
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load project");
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  React.useEffect(() => {
    loadCore();
  }, [loadCore]);

  const loadFiles = React.useCallback(async (revId: string) => {
    try {
      const res = await apiClient.listRevisionFiles(revId);
      setFiles(res.items);
      setSelectedFile((cur) => (cur && res.items.some((f) => f.id === cur.id) ? cur : null));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load revision files");
    }
  }, []);

  React.useEffect(() => {
    if (selectedRevId) {
      loadFiles(selectedRevId);
    } else {
      setFiles([]);
      setSelectedFile(null);
    }
  }, [selectedRevId, loadFiles]);

  const loadJobDetails = React.useCallback(async (jobId: string) => {
    try {
      const [ev, art] = await Promise.all([
        apiClient.listJobEvents(jobId),
        apiClient.listJobArtifacts(jobId),
      ]);
      setJobEvents(ev);
      setJobArtifacts(art);
    } catch {
      // non-fatal during polling
    }
  }, []);

  React.useEffect(() => {
    if (!selectedJobId) {
      setJobEvents([]);
      setJobArtifacts([]);
      return;
    }
    loadJobDetails(selectedJobId);
    const disconnect = apiClient.connectJobStream(selectedJobId, () => {
      loadJobDetails(selectedJobId);
      apiClient
        .getJob(selectedJobId)
        .then((updated) => setJobs((prev) => prev.map((j) => (j.id === updated.id ? updated : j))))
        .catch(() => {});
    });
    return disconnect;
  }, [selectedJobId, loadJobDetails]);

  const handleInspectFile = async (file: SourceFile) => {
    setSelectedFile(file);
    setFileLoading(true);
    try {
      const { content } = await apiClient.fetchFileContent(file.id);
      setFileContent(content);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load file content");
    } finally {
      setFileLoading(false);
    }
  };

  const handleCreateRevision = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      const rev = await apiClient.createRevision(projectId, {
        label: revLabel.trim(),
        description: revDesc.trim() || undefined,
      });
      setRevLabel("");
      setRevDesc("");
      setRevModalOpen(false);
      await loadCore();
      setSelectedRevId(rev.id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create revision");
    }
  };

  const handleUploadFile = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (!file || !selectedRevId) return;
    setUploadBusy(true);
    setError(null);
    try {
      const uploaded = await apiClient.uploadRevisionFile(selectedRevId, {
        file,
        relative_path: relativePath.trim() || file.name,
      });
      setRelativePath("");
      await loadFiles(selectedRevId);
      await loadCore();
      await handleInspectFile(uploaded);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Upload failed");
    } finally {
      setUploadBusy(false);
      e.target.value = "";
    }
  };

  const handleSealRevision = async () => {
    if (!selectedRev) return;
    if (
      !window.confirm(
        `Seal revision "${selectedRev.label}"? Sealed revisions are permanently immutable and hashed with SHA-256.`,
      )
    ) {
      return;
    }
    try {
      await apiClient.sealRevision(selectedRev.id);
      await loadCore();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to seal revision");
    }
  };

  const handleSubmitJob = async () => {
    if (!selectedRev) {
      setError("Select a sealed revision first.");
      return;
    }
    setJobBusy(true);
    setError(null);
    try {
      const created = await apiClient.submitJob({
        project_id: projectId,
        revision_id: selectedRev.id,
        job_type: jobType,
        target_worker_type: targetWorkerType || undefined,
        config_json: jobType === "REFERENCE" ? { task_name: "manifest_digest" } : {},
      });
      await loadCore();
      setSelectedJobId(created.id);
      setTab("jobs");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to submit job");
    } finally {
      setJobBusy(false);
    }
  };

  const handleCancelJob = async (jobId: string) => {
    try {
      await apiClient.cancelJob(jobId);
      await loadCore();
      await loadJobDetails(jobId);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Cancel failed");
    }
  };

  if (loading && !project) {
    return <LoadingState label="Loading project workbench..." />;
  }

  if (!project) {
    return (
      <div className="mx-auto max-w-4xl space-y-4">
        {error ? <ErrorBanner message={error} onRetry={loadCore} /> : null}
        <Link href="/projects" className="text-xs text-[#60a5fa] hover:underline">
          ← Back to Projects
        </Link>
      </div>
    );
  }

  return (
    <div className="mx-auto max-w-7xl space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-start justify-between gap-4 border-b border-[#1e2430] pb-4">
        <div className="min-w-0">
          <Link
            href="/projects"
            className="mb-1 inline-flex items-center gap-1 text-[11px] text-[#7c879b] hover:text-[#e2e8f0]"
          >
            <ArrowLeft className="h-3 w-3" /> Projects
          </Link>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-lg font-semibold text-[#f1f5f9]">{project.name}</h1>
            <Badge tone={project.visibility === "PRIVATE" ? "amber" : "neutral"}>
              {project.visibility}
            </Badge>
            <Badge tone="blue">{project.my_role ?? "VIEWER"}</Badge>
          </div>
          <p className="mt-1 text-xs text-[#7c879b]">
            {project.description || "No description provided."}{" "}
            {project.top_module ? (
              <span className="ml-2 font-mono text-[11px] text-[#94a3b8]">
                top: {project.top_module}
              </span>
            ) : null}
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button variant="secondary" size="sm" onClick={() => setRevModalOpen(true)}>
            <Plus className="h-3.5 w-3.5" /> New Revision
          </Button>
          <Button
            size="sm"
            disabled={!selectedRev || selectedRev.status !== "SEALED"}
            onClick={handleSubmitJob}
            loading={jobBusy}
            title={
              selectedRev?.status !== "SEALED"
                ? "Seal the selected revision before submitting a job"
                : "Submit reference manifest_digest job"
            }
          >
            <Play className="h-3.5 w-3.5" /> Run Reference Job
          </Button>
        </div>
      </div>

      {error ? <ErrorBanner message={error} onRetry={loadCore} /> : null}

      {/* Tabs */}
      <div role="tablist" className="flex items-center gap-1 border-b border-[#1e2430]">
        <button
          type="button"
          role="tab"
          aria-selected={tab === "revisions"}
          onClick={() => setTab("revisions")}
          className={`px-3 py-2 text-xs font-medium border-b-2 cursor-pointer ${
            tab === "revisions"
              ? "border-[#3b82f6] text-[#93c5fd]"
              : "border-transparent text-[#94a3b8] hover:text-[#e2e8f0]"
          }`}
        >
          Revisions & Files ({revisions.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={tab === "jobs"}
          onClick={() => setTab("jobs")}
          className={`px-3 py-2 text-xs font-medium border-b-2 cursor-pointer ${
            tab === "jobs"
              ? "border-[#3b82f6] text-[#93c5fd]"
              : "border-transparent text-[#94a3b8] hover:text-[#e2e8f0]"
          }`}
        >
          Jobs & Live Logs ({jobs.length})
        </button>
      </div>

      {tab === "revisions" ? (
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
          {/* Revision list */}
          <Panel title="Design Revisions" className="xl:col-span-4">
            {revisions.length === 0 ? (
              <EmptyState
                title="No revisions yet"
                description="Create a design revision to upload RTL/constraint files and freeze an immutable SHA-256 snapshot."
                action={
                  <Button size="sm" onClick={() => setRevModalOpen(true)}>
                    <Plus className="h-3.5 w-3.5" /> Create Revision
                  </Button>
                }
              />
            ) : (
              <div className="space-y-2">
                {revisions.map((rev) => (
                  <button
                    key={rev.id}
                    type="button"
                    onClick={() => setSelectedRevId(rev.id)}
                    className={`w-full rounded-[4px] border p-2.5 text-left transition-colors cursor-pointer ${
                      rev.id === selectedRevId
                        ? "border-[#2563eb] bg-[#172554]/40"
                        : "border-[#1e2430] bg-[#0a0d12] hover:border-[#2e3a4e]"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="font-mono text-xs font-semibold text-[#e2e8f0]">
                        #{rev.revision_number} · {rev.label}
                      </span>
                      <StatusPill status={rev.status} />
                    </div>
                    <div className="mt-1 flex items-center justify-between font-mono text-[10px] text-[#64748b]">
                      <span>
                        {rev.file_count ?? 0} {(rev.file_count ?? 0) === 1 ? "file" : "files"}
                      </span>
                      <span>
                        {rev.manifest_hash
                          ? `sha256:${rev.manifest_hash.slice(0, 10)}`
                          : "unsealed"}
                      </span>
                    </div>
                  </button>
                ))}
              </div>
            )}
          </Panel>

          {/* File explorer + Monaco viewer */}
          <div className="space-y-4 xl:col-span-8">
            <Panel
              title={
                selectedRev
                  ? `Files · #${selectedRev.revision_number} ${selectedRev.label}`
                  : "File Explorer"
              }
              subtitle={
                selectedRev?.status === "SEALED"
                  ? `Immutable snapshot · manifest sha256: ${selectedRev.manifest_hash ?? ""}`
                  : "Upload source files before sealing this revision"
              }
              actions={
                selectedRev?.status === "OPEN" ? (
                  <Button size="sm" variant="secondary" onClick={handleSealRevision}>
                    <Lock className="h-3.5 w-3.5" /> Seal Snapshot
                  </Button>
                ) : null
              }
            >
              {!selectedRev ? (
                <EmptyState
                  title="Select a revision"
                  description="Choose or create a design revision to inspect its files."
                />
              ) : (
                <div className="space-y-3">
                  {selectedRev.status === "OPEN" ? (
                    <div className="flex flex-wrap items-center gap-2 rounded-[4px] border border-[#1e2430] bg-[#0a0d12] p-2.5">
                      <Input
                        className="flex-1 min-w-[180px]"
                        placeholder="Relative path (e.g. rtl/alu32.sv)"
                        value={relativePath}
                        onChange={(e) => setRelativePath(e.target.value)}
                      />
                      <label className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-[4px] border border-[#263042] bg-[#141923] px-3 text-xs font-medium text-[#e5e7eb] hover:bg-[#1b2230]">
                        <Upload className="h-3.5 w-3.5" />
                        {uploadBusy ? "Uploading..." : "Upload File"}
                        <input
                          type="file"
                          className="hidden"
                          disabled={uploadBusy}
                          onChange={handleUploadFile}
                        />
                      </label>
                    </div>
                  ) : null}

                  {files.length === 0 ? (
                    <EmptyState
                      icon={<FileCode2 className="h-5 w-5" />}
                      title="No files in this revision"
                      description="Upload Verilog, SystemVerilog, SDC, TCL, JSON, or documentation files."
                    />
                  ) : (
                    <div className="divide-y divide-[#161c26] rounded-[4px] border border-[#1e2430] bg-[#0a0d12]">
                      {files.map((sf) => (
                        <div
                          key={sf.id}
                          className={`flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs ${
                            selectedFile?.id === sf.id ? "bg-[#172554]/30" : "hover:bg-[#141923]/60"
                          }`}
                        >
                          <button
                            type="button"
                            onClick={() => handleInspectFile(sf)}
                            className="flex min-w-0 flex-1 items-center gap-2 text-left cursor-pointer"
                          >
                            <FileCode2 className="h-3.5 w-3.5 shrink-0 text-[#60a5fa]" />
                            <span className="truncate font-mono text-[#e2e8f0]">
                              {sf.relative_path}
                            </span>
                            <Badge tone="neutral">{sf.file_kind}</Badge>
                          </button>
                          <div className="flex items-center gap-3 font-mono text-[10px] text-[#64748b]">
                            <span>{sf.size_bytes} B</span>
                            <span title={sf.sha256_hash}>sha256:{sf.sha256_hash.slice(0, 10)}</span>
                            <a
                              href={apiClient.fileDownloadUrl(sf.id)}
                              className="text-[#60a5fa] hover:text-[#93c5fd]"
                              title="Download verified file"
                              aria-label={`Download ${sf.relative_path}`}
                            >
                              <Download className="h-3.5 w-3.5" />
                            </a>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}

                  {selectedFile ? (
                    <div className="space-y-1.5 pt-2">
                      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 font-mono text-[10px] text-[#94a3b8]">
                        <span className="min-w-0 truncate">
                          {selectedFile.relative_path} (read-only Monaco)
                        </span>
                        <span
                          className="break-all sm:break-normal"
                          title={selectedFile.sha256_hash}
                        >
                          sha256: {selectedFile.sha256_hash.slice(0, 16)}…
                        </span>
                      </div>
                      {fileLoading ? (
                        <LoadingState label="Reading file content..." />
                      ) : (
                        <CodeViewer filename={selectedFile.relative_path} content={fileContent} />
                      )}
                    </div>
                  ) : null}
                </div>
              )}
            </Panel>
          </div>
        </div>
      ) : (
        <div className="space-y-4">
          {/* Job submission bar */}
          <Panel
            title="Submit Execution Job"
            subtitle="Only REFERENCE (manifest_digest) executes in M1; other EDA types are registered as planned capabilities."
          >
            <div className="flex flex-wrap items-end gap-3">
              <div className="min-w-[180px]">
                <label
                  htmlFor="job-revision"
                  className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-[#94a3b8]"
                >
                  Revision
                </label>
                <Select
                  id="job-revision"
                  value={selectedRevId ?? ""}
                  onChange={(e) => setSelectedRevId(e.target.value)}
                >
                  {revisions.map((r) => (
                    <option key={r.id} value={r.id}>
                      #{r.revision_number} {r.label} ({r.status})
                    </option>
                  ))}
                </Select>
              </div>
              <div className="min-w-[180px]">
                <label
                  htmlFor="job-type"
                  className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-[#94a3b8]"
                >
                  Job Type
                </label>
                <Select
                  id="job-type"
                  value={jobType}
                  onChange={(e) => setJobType(e.target.value as JobType)}
                >
                  <option value="REFERENCE">REFERENCE (M1 Active)</option>
                  <option value="SIMULATION">SIMULATION (Planned M2)</option>
                  <option value="SYNTHESIS">SYNTHESIS (Planned M2-M3)</option>
                  <option value="VERIFICATION">VERIFICATION (Planned M3)</option>
                  <option value="PHYSICAL_DESIGN">PHYSICAL_DESIGN (Planned M4)</option>
                </Select>
              </div>
              <div className="min-w-[160px]">
                <label
                  htmlFor="job-worker-target"
                  className="mb-1 block font-mono text-[10px] uppercase tracking-wider text-[#94a3b8]"
                >
                  Target Worker
                </label>
                <Select
                  id="job-worker-target"
                  value={targetWorkerType}
                  onChange={(e) =>
                    setTargetWorkerType(e.target.value as "" | "CLOUD" | "SELF_HOSTED")
                  }
                >
                  <option value="">Any available</option>
                  <option value="CLOUD">Cloud worker</option>
                  <option value="SELF_HOSTED">Self-hosted agent</option>
                </Select>
              </div>
              <Button loading={jobBusy} disabled={!selectedRev} onClick={handleSubmitJob}>
                <Play className="h-3.5 w-3.5" /> Submit Job
              </Button>
            </div>
          </Panel>

          <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
            {/* Job history */}
            <Panel title="Job History" className="xl:col-span-5">
              {jobs.length === 0 ? (
                <EmptyState
                  title="No jobs submitted"
                  description="Seal a revision and submit a reference job to verify execution orchestration."
                />
              ) : (
                <div className="space-y-2">
                  {jobs.map((job) => (
                    <button
                      key={job.id}
                      type="button"
                      onClick={() => setSelectedJobId(job.id)}
                      className={`w-full rounded-[4px] border p-2.5 text-left cursor-pointer ${
                        job.id === selectedJobId
                          ? "border-[#2563eb] bg-[#172554]/40"
                          : "border-[#1e2430] bg-[#0a0d12] hover:border-[#2e3a4e]"
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-mono text-xs text-[#e2e8f0]">
                          {job.job_type} · {job.id.slice(0, 8)}
                        </span>
                        <StatusPill status={job.status} />
                      </div>
                      <div className="mt-1 font-mono text-[10px] text-[#64748b]">
                        {new Date(job.queued_at).toLocaleString()}
                      </div>
                    </button>
                  ))}
                </div>
              )}
            </Panel>

            {/* Live events + logs + artifacts */}
            <div className="space-y-4 xl:col-span-7">
              <Panel
                title={
                  selectedJob
                    ? `Execution Monitor · ${selectedJob.id.slice(0, 8)}`
                    : "Execution Monitor"
                }
                actions={
                  selectedJob && ["QUEUED", "CLAIMED", "RUNNING"].includes(selectedJob.status) ? (
                    <Button
                      size="sm"
                      variant="danger"
                      onClick={() => handleCancelJob(selectedJob.id)}
                    >
                      <StopCircle className="h-3.5 w-3.5" /> Cancel
                    </Button>
                  ) : null
                }
              >
                {!selectedJob ? (
                  <EmptyState
                    title="Select a job"
                    description="Click any job to inspect live WebSocket events, logs, and verified output artifacts."
                  />
                ) : (
                  <div className="space-y-4">
                    <div className="flex flex-wrap items-center gap-3 text-xs">
                      <StatusPill status={selectedJob.status} />
                      <span className="font-mono text-[11px] text-[#94a3b8]">
                        retries: {selectedJob.retry_count}/{selectedJob.max_retries}
                      </span>
                      <span className="font-mono text-[11px] text-[#94a3b8]">
                        timeout: {selectedJob.timeout_seconds}s
                      </span>
                    </div>

                    {selectedJob.error_message ? (
                      <ErrorBanner message={selectedJob.error_message} />
                    ) : null}

                    <div>
                      <div className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                        Structured Event & Log Stream
                      </div>
                      <div className="max-h-72 overflow-y-auto rounded-[4px] border border-[#1e2430] bg-[#07090d] p-2.5 font-mono text-[11px] space-y-1">
                        {jobEvents.length === 0 ? (
                          <div className="text-[#475569]">No events recorded yet.</div>
                        ) : (
                          jobEvents.map((ev) => (
                            <div key={ev.id} className="flex gap-2">
                              <span className="text-[#94a3b8] shrink-0">
                                #{String(ev.sequence_number).padStart(2, "0")}
                              </span>
                              <span
                                className={`shrink-0 ${
                                  ev.level === "ERROR"
                                    ? "text-[#f87171]"
                                    : ev.level === "WARNING"
                                      ? "text-[#fbbf24]"
                                      : "text-[#60a5fa]"
                                }`}
                              >
                                [{ev.event_type}]
                              </span>
                              <span className="text-[#cbd5e1] break-words">{ev.message}</span>
                            </div>
                          ))
                        )}
                      </div>
                    </div>

                    <div>
                      <div className="mb-1.5 font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                        Output Artifacts ({jobArtifacts.length})
                      </div>
                      {jobArtifacts.length === 0 ? (
                        <div className="rounded-[4px] border border-dashed border-[#242c3c] p-3 text-xs text-[#64748b]">
                          No artifacts uploaded for this job yet.
                        </div>
                      ) : (
                        <div className="space-y-2">
                          {jobArtifacts.map((art) => (
                            <div
                              key={art.id}
                              className="flex flex-wrap items-center justify-between gap-2 rounded-[4px] border border-[#1e2430] bg-[#0a0d12] px-3 py-2 text-xs"
                            >
                              <div className="min-w-0">
                                <div className="font-mono text-[#e2e8f0]">{art.name}</div>
                                <div className="font-mono text-[10px] text-[#64748b]">
                                  {art.size_bytes} B · sha256:{art.sha256_hash.slice(0, 16)}...
                                </div>
                              </div>
                              <div className="flex items-center gap-2">
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  onClick={async () => {
                                    try {
                                      const res = await apiClient.fetchArtifactContent(art.id);
                                      setArtifactPreview({
                                        name: art.name,
                                        content: res.content,
                                        sha256: res.sha256 ?? art.sha256_hash,
                                      });
                                    } catch (err) {
                                      setError(
                                        err instanceof Error
                                          ? err.message
                                          : "Failed to load artifact content",
                                      );
                                    }
                                  }}
                                >
                                  Inspect
                                </Button>
                                <a
                                  href={apiClient.artifactDownloadUrl(art.id)}
                                  aria-label={`Download ${art.name}`}
                                  title={`Download ${art.name}`}
                                  className="inline-flex h-7 items-center justify-center rounded-[4px] border border-transparent px-2 text-xs text-[#9ca3af] hover:bg-[#141923] hover:text-[#f3f4f6]"
                                >
                                  <Download className="h-3.5 w-3.5" />
                                </a>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </Panel>
            </div>
          </div>
        </div>
      )}

      {/* New Revision modal */}
      <Modal
        open={revModalOpen}
        onClose={() => setRevModalOpen(false)}
        title="Create Design Revision"
        description="Revisions begin OPEN for file uploads and become strictly immutable once sealed."
      >
        <form onSubmit={handleCreateRevision} className="space-y-3">
          <div>
            <label className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]">
              Revision Label
            </label>
            <Input
              value={revLabel}
              onChange={(e) => setRevLabel(e.target.value)}
              placeholder="e.g. rev-001-baseline"
              required
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]">
              Notes
            </label>
            <Textarea
              rows={3}
              value={revDesc}
              onChange={(e) => setRevDesc(e.target.value)}
              placeholder="Snapshot changelog or synthesis baseline notes..."
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="secondary" onClick={() => setRevModalOpen(false)}>
              Cancel
            </Button>
            <Button type="submit">Create Revision</Button>
          </div>
        </form>
      </Modal>

      {/* Artifact preview modal */}
      <Modal
        open={Boolean(artifactPreview)}
        onClose={() => setArtifactPreview(null)}
        title={artifactPreview?.name ?? "Artifact"}
        description={artifactPreview ? `SHA-256: ${artifactPreview.sha256}` : undefined}
      >
        {artifactPreview ? (
          <CodeViewer
            filename={artifactPreview.name}
            content={artifactPreview.content}
            height="340px"
          />
        ) : null}
      </Modal>
    </div>
  );
}
