"use client";

import * as React from "react";
import type { PdkConfiguration, Project, ProjectVisibility } from "@vlsi-studio/shared-types";
import { Button, ErrorBanner, Input, Modal, Select, Textarea } from "@vlsi-studio/ui";
import { apiClient } from "@/lib/api";
import { useStudioStore } from "@/lib/store";

export function CreateProjectModal({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (project: Project) => void;
}) {
  const { organizations, activeOrgId } = useStudioStore();
  const [orgId, setOrgId] = React.useState(activeOrgId ?? "");
  const [name, setName] = React.useState("");
  const [topModule, setTopModule] = React.useState("");
  const [description, setDescription] = React.useState("");
  const [visibility, setVisibility] = React.useState<ProjectVisibility>("ORGANIZATION");
  const [pdkId, setPdkId] = React.useState("");
  const [pdks, setPdks] = React.useState<PdkConfiguration[]>([]);
  const [submitting, setSubmitting] = React.useState(false);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    if (!open) return;
    setOrgId(activeOrgId ?? organizations[0]?.id ?? "");
    setError(null);
    apiClient
      .listPdks()
      .then((list) => setPdks(list))
      .catch(() => setPdks([]));
  }, [open, activeOrgId, organizations]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!orgId || !name.trim()) {
      setError("Organization and project name are required.");
      return;
    }
    setSubmitting(true);
    setError(null);
    try {
      const created = await apiClient.createProject({
        organization_id: orgId,
        name: name.trim(),
        top_module: topModule.trim() || undefined,
        description: description.trim() || undefined,
        visibility,
        default_pdk_id: pdkId || null,
      });
      setName("");
      setTopModule("");
      setDescription("");
      setPdkId("");
      onCreated(created);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create project");
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Create Digital ASIC Project"
      description="Initialize a scoped repository for immutable design revisions and execution runs."
    >
      <form onSubmit={handleSubmit} className="space-y-3.5">
        {error ? <ErrorBanner message={error} /> : null}
        <div>
          <label className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]">
            Organization
          </label>
          <Select value={orgId} onChange={(e) => setOrgId(e.target.value)} required>
            {organizations.map((org) => (
              <option key={org.id} value={org.id}>
                {org.name} ({org.my_role ?? "MEMBER"})
              </option>
            ))}
          </Select>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <label className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]">
              Project Name
            </label>
            <Input
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="e.g. rv32i-core"
              required
              minLength={2}
            />
          </div>
          <div>
            <label className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]">
              Top Module
            </label>
            <Input
              value={topModule}
              onChange={(e) => setTopModule(e.target.value)}
              placeholder="e.g. rv32i_top"
            />
          </div>
        </div>

        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div>
            <label className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]">
              Visibility
            </label>
            <Select
              value={visibility}
              onChange={(e) => setVisibility(e.target.value as ProjectVisibility)}
            >
              <option value="ORGANIZATION">Organization</option>
              <option value="PRIVATE">Private (restricted)</option>
            </Select>
          </div>
          <div>
            <label className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]">
              Default PDK
            </label>
            <Select value={pdkId} onChange={(e) => setPdkId(e.target.value)}>
              <option value="">None selected</option>
              {pdks.map((pdk) => (
                <option key={pdk.id} value={pdk.id}>
                  {pdk.name} ({pdk.slug})
                </option>
              ))}
            </Select>
          </div>
        </div>

        <div>
          <label className="mb-1 block text-[11px] font-medium uppercase tracking-wider text-[#94a3b8]">
            Description
          </label>
          <Textarea
            rows={3}
            value={description}
            onChange={(e) => setDescription(e.target.value)}
            placeholder="Target architecture, clock domain notes, or verification goals..."
          />
        </div>

        <div className="flex items-center justify-end gap-2 pt-2">
          <Button type="button" variant="secondary" onClick={onClose}>
            Cancel
          </Button>
          <Button type="submit" loading={submitting}>
            Create Project
          </Button>
        </div>
      </form>
    </Modal>
  );
}
