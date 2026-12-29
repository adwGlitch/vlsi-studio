"use client";

import * as React from "react";
import type {
  AuditLog,
  HealthResponse,
  OrganizationMember,
  PdkConfiguration,
  ReadinessResponse,
  Role,
  Worker,
} from "@vlsi-studio/shared-types";
import { Badge, Button, ErrorBanner, Input, Panel, Select, StatusPill } from "@vlsi-studio/ui";
import { Check, Copy, RefreshCw, Shield, Server } from "lucide-react";
import { apiClient } from "@/lib/api";
import { useStudioStore } from "@/lib/store";

export default function SettingsPage() {
  const { user, organizations, activeOrgId, setOrganizations } = useStudioStore();
  const activeOrg = organizations.find((o) => o.id === activeOrgId) ?? organizations[0] ?? null;

  const [members, setMembers] = React.useState<OrganizationMember[]>([]);
  const [workers, setWorkers] = React.useState<Worker[]>([]);
  const [pdks, setPdks] = React.useState<PdkConfiguration[]>([]);
  const [auditLogs, setAuditLogs] = React.useState<AuditLog[]>([]);
  const [health, setHealth] = React.useState<HealthResponse | null>(null);
  const [readiness, setReadiness] = React.useState<ReadinessResponse | null>(null);
  const [error, setError] = React.useState<string | null>(null);

  const [newOrgName, setNewOrgName] = React.useState("");
  const [memberEmail, setMemberEmail] = React.useState("");
  const [memberRole, setMemberRole] = React.useState<Role>("ENGINEER");
  const [workerName, setWorkerName] = React.useState("");
  const [workerHost, setWorkerHost] = React.useState("");
  const [issuedToken, setIssuedToken] = React.useState<string | null>(null);
  const [copied, setCopied] = React.useState(false);

  const load = React.useCallback(async () => {
    setError(null);
    try {
      const [h, wList, pList] = await Promise.all([
        apiClient.health(),
        apiClient.listWorkers(),
        apiClient.listPdks(),
      ]);
      setHealth(h);
      setWorkers(wList);
      setPdks(pList);

      try {
        setReadiness(await apiClient.readiness());
      } catch {
        setReadiness({
          status: "not_ready",
          dependencies: { api: { status: "error", detail: "Readiness endpoint returned 503" } },
          timestamp: new Date().toISOString(),
        });
      }

      if (activeOrg) {
        const mems = await apiClient.listOrganizationMembers(activeOrg.id);
        setMembers(mems);
        if (activeOrg.my_role === "OWNER" || activeOrg.my_role === "ADMIN") {
          const logs = await apiClient.listAuditLogs(activeOrg.id, 1, 20);
          setAuditLogs(logs.items);
        } else {
          setAuditLogs([]);
        }
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load settings");
    }
  }, [activeOrg]);

  React.useEffect(() => {
    load();
  }, [load]);

  const handleCreateOrg = async (e: React.FormEvent) => {
    e.preventDefault();
    try {
      await apiClient.createOrganization({ name: newOrgName.trim() });
      setNewOrgName("");
      const updated = await apiClient.listOrganizations(1, 50);
      setOrganizations(updated.items);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to create organization");
    }
  };

  const handleAddMember = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeOrg) return;
    try {
      await apiClient.addOrganizationMember(activeOrg.id, {
        email: memberEmail.trim(),
        role: memberRole,
      });
      setMemberEmail("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to add member");
    }
  };

  const handleProvisionWorker = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!activeOrg) return;
    try {
      const resp = await apiClient.provisionSelfHostedWorker({
        organization_id: activeOrg.id,
        name: workerName.trim(),
        hostname: workerHost.trim(),
        supported_pdks_json: ["sky130_fd_sc_hd"],
      });
      setIssuedToken(resp.worker_token);
      setWorkerName("");
      setWorkerHost("");
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to provision worker");
    }
  };

  return (
    <div className="mx-auto max-w-6xl space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1e2430] pb-4">
        <div>
          <h1 className="text-lg font-semibold text-[#f1f5f9]">Settings & Governance</h1>
          <p className="mt-0.5 text-xs text-[#7c879b]">
            Session security, organization RBAC, self-hosted worker provisioning, PDK registry, and
            health checks.
          </p>
        </div>
        <Button variant="secondary" size="sm" onClick={load}>
          <RefreshCw className="h-3.5 w-3.5" /> Refresh
        </Button>
      </div>

      {error ? <ErrorBanner message={error} onRetry={load} /> : null}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Panel title="Account & Session" subtitle="Authenticated via HTTP-only cookies">
          <dl className="space-y-2 text-xs">
            <div className="flex justify-between">
              <dt className="text-[#64748b]">Name</dt>
              <dd className="text-[#e2e8f0]">{user?.full_name}</dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-[#64748b]">Email</dt>
              <dd className="font-mono text-[#e2e8f0]">{user?.email}</dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-[#64748b]">User ID</dt>
              <dd className="font-mono text-[11px] text-[#94a3b8]">{user?.id}</dd>
            </div>
            <div className="flex justify-between">
              <dt className="text-[#64748b]">Token Storage</dt>
              <dd>
                <Badge tone="green">HTTP-Only Cookie (No localStorage)</Badge>
              </dd>
            </div>
          </dl>
        </Panel>

        <Panel title="Control Plane Health" subtitle="Live /health & /health/ready probes">
          <div className="space-y-2 text-xs">
            <div className="flex items-center justify-between">
              <span className="text-[#64748b]">API Liveness</span>
              <StatusPill status={health?.status ?? "ERROR"} />
            </div>
            <div className="flex items-center justify-between">
              <span className="text-[#64748b]">Version</span>
              <span className="font-mono text-[#cbd5e1]">{health?.version ?? "—"}</span>
            </div>
            <div className="flex items-center justify-between">
              <span className="text-[#64748b]">Readiness</span>
              <StatusPill status={readiness?.status ?? "ERROR"} />
            </div>
            {readiness?.dependencies
              ? Object.entries(readiness.dependencies).map(([dep, info]) => (
                  <div
                    key={dep}
                    className="flex items-center justify-between rounded-[4px] border border-[#1e2430] bg-[#0a0d12] px-2.5 py-1.5"
                  >
                    <span className="font-mono text-[11px] text-[#94a3b8]">
                      {dep} ({info.backend ?? "n/a"})
                    </span>
                    <StatusPill status={info.status} />
                  </div>
                ))
              : null}
          </div>
        </Panel>
      </div>

      {/* Organizations & Members */}
      <Panel
        title={`Organization · ${activeOrg?.name ?? "None"}`}
        subtitle="Role hierarchy: OWNER > ADMIN > ENGINEER > VIEWER"
      >
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
          <div className="space-y-3">
            <div className="font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
              Members ({members.length})
            </div>
            <div className="divide-y divide-[#161c26] rounded-[4px] border border-[#1e2430] bg-[#0a0d12]">
              {members.map((m) => (
                <div key={m.id} className="flex items-center justify-between px-3 py-2 text-xs">
                  <div>
                    <div className="text-[#e2e8f0]">{m.full_name}</div>
                    <div className="font-mono text-[10px] text-[#64748b]">{m.email}</div>
                  </div>
                  <Badge tone="blue">{m.role}</Badge>
                </div>
              ))}
            </div>
          </div>

          <div className="space-y-4">
            <form onSubmit={handleAddMember} className="space-y-2.5">
              <div className="font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                Add Registered User to Workspace
              </div>
              <div className="flex flex-wrap gap-2">
                <Input
                  className="flex-1 min-w-[180px]"
                  type="email"
                  value={memberEmail}
                  onChange={(e) => setMemberEmail(e.target.value)}
                  placeholder="colleague@example.com"
                  required
                />
                <Select
                  className="w-32"
                  value={memberRole}
                  onChange={(e) => setMemberRole(e.target.value as Role)}
                >
                  <option value="VIEWER">VIEWER</option>
                  <option value="ENGINEER">ENGINEER</option>
                  <option value="ADMIN">ADMIN</option>
                  <option value="OWNER">OWNER</option>
                </Select>
                <Button type="submit" size="md">
                  Add
                </Button>
              </div>
            </form>

            <form onSubmit={handleCreateOrg} className="space-y-2.5 border-t border-[#1e2430] pt-4">
              <div className="font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                Create New Organization
              </div>
              <div className="flex gap-2">
                <Input
                  value={newOrgName}
                  onChange={(e) => setNewOrgName(e.target.value)}
                  placeholder="e.g. Silicon Research Lab"
                  required
                  minLength={2}
                />
                <Button type="submit" variant="secondary">
                  Create
                </Button>
              </div>
            </form>
          </div>
        </div>
      </Panel>

      {/* Self-hosted worker fleet */}
      <Panel
        title="Worker Fleet & Self-Hosted Agents"
        subtitle="Self-hosted nodes poll outbound only (zero inbound firewall ports); private PDKs remain local."
      >
        <div className="space-y-4">
          <form onSubmit={handleProvisionWorker} className="flex flex-wrap items-end gap-2.5">
            <div className="flex-1 min-w-[180px]">
              <label
                htmlFor="worker-name"
                className="mb-1 block font-mono text-[10px] uppercase text-[#94a3b8]"
              >
                Worker Name
              </label>
              <Input
                id="worker-name"
                value={workerName}
                onChange={(e) => setWorkerName(e.target.value)}
                placeholder="lab-agent-01"
                required
              />
            </div>
            <div className="flex-1 min-w-[180px]">
              <label
                htmlFor="worker-host"
                className="mb-1 block font-mono text-[10px] uppercase text-[#94a3b8]"
              >
                Hostname
              </label>
              <Input
                id="worker-host"
                value={workerHost}
                onChange={(e) => setWorkerHost(e.target.value)}
                placeholder="eda-server.local"
                required
              />
            </div>
            <Button type="submit">
              <Server className="h-3.5 w-3.5" /> Provision Agent Token
            </Button>
          </form>

          {issuedToken ? (
            <div className="rounded-[4px] border border-[#92400e] bg-[#451a03]/40 p-3 text-xs">
              <div className="font-semibold text-[#fcd34d]">
                One-time Worker Token (store securely; hashed on server)
              </div>
              <div className="mt-2 flex items-center gap-2">
                <code className="flex-1 overflow-x-auto rounded bg-[#090b10] px-2.5 py-1.5 font-mono text-[11px] text-[#e2e8f0]">
                  {issuedToken}
                </code>
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={async () => {
                    await navigator.clipboard.writeText(issuedToken);
                    setCopied(true);
                    setTimeout(() => setCopied(false), 2000);
                  }}
                >
                  {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                </Button>
              </div>
              <div className="mt-2 font-mono text-[10px] text-[#fde68a]">
                Run agent: VLSI_AGENT_WORKER_TOKEN=&lt;token&gt; python -m agent.main
              </div>
            </div>
          ) : null}

          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
            {workers.map((w) => (
              <div
                key={w.id}
                className="rounded-[4px] border border-[#1e2430] bg-[#0a0d12] p-3 text-xs"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium text-[#e2e8f0]">{w.name}</span>
                  <StatusPill status={w.status} />
                </div>
                <div className="mt-1 font-mono text-[10px] text-[#64748b]">
                  {w.worker_type} · {w.hostname} · v{w.version}
                </div>
              </div>
            ))}
          </div>
        </div>
      </Panel>

      {/* PDK Registry */}
      <Panel
        title="PDK Configuration Registry"
        subtitle="Open baseline + private local-only PDK metadata"
      >
        <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
          {pdks.map((pdk) => (
            <div
              key={pdk.id}
              className="rounded-[4px] border border-[#1e2430] bg-[#0a0d12] p-3 text-xs"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-medium text-[#e2e8f0]">{pdk.name}</span>
                <Badge tone={pdk.is_private ? "amber" : "green"}>
                  {pdk.is_private ? "PRIVATE" : "OPEN"}
                </Badge>
              </div>
              <div className="mt-1 font-mono text-[10px] text-[#64748b]">
                {pdk.slug} · {pdk.process_node_nm ? `${pdk.process_node_nm}nm` : "n/a"} ·{" "}
                {pdk.license_spdx ?? "license n/a"}
              </div>
            </div>
          ))}
        </div>
      </Panel>

      {/* Audit Logs */}
      <Panel
        title="Audit Log (Recent 20)"
        subtitle="Security & lifecycle trace visible to organization ADMIN/OWNER"
      >
        {auditLogs.length === 0 ? (
          <div className="flex items-center gap-2 text-xs text-[#64748b]">
            <Shield className="h-4 w-4" /> No audit entries returned for your current role.
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="border-b border-[#1e2430] font-mono text-[10px] uppercase tracking-wider text-[#64748b]">
                <tr>
                  <th className="py-2 pr-3">Time</th>
                  <th className="py-2 pr-3">Action</th>
                  <th className="py-2 pr-3">Resource</th>
                  <th className="py-2">Status</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[#161c26]">
                {auditLogs.map((log) => (
                  <tr key={log.id}>
                    <td className="py-2 pr-3 font-mono text-[10px] text-[#64748b]">
                      {new Date(log.created_at).toLocaleString()}
                    </td>
                    <td className="py-2 pr-3 font-mono text-[11px] text-[#e2e8f0]">{log.action}</td>
                    <td className="py-2 pr-3 font-mono text-[11px] text-[#94a3b8]">
                      {log.resource_type}
                    </td>
                    <td className="py-2">
                      <StatusPill status={log.status} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}
