import {
  ApiErrorResponseSchema,
  ArtifactSchema,
  AuditLogSchema,
  DashboardSummarySchema,
  DesignRevisionSchema,
  EdaJobSchema,
  HealthResponseSchema,
  JobEventSchema,
  OrganizationMemberSchema,
  OrganizationSchema,
  PdkConfigurationSchema,
  ProjectSchema,
  ReadinessResponseSchema,
  SourceFileSchema,
  UserSchema,
  WorkerProvisionResponseSchema,
  WorkerSchema,
  WsMessageSchema,
  paginatedSchema,
  type Artifact,
  type AuditLog,
  type DashboardSummary,
  type DesignRevision,
  type EdaJob,
  type HealthResponse,
  type JobEvent,
  type JobType,
  type Organization,
  type OrganizationMember,
  type PdkConfiguration,
  type Project,
  type ProjectVisibility,
  type ReadinessResponse,
  type Role,
  type SourceFile,
  type User,
  type Worker,
  type WorkerProvisionResponse,
  type WsMessage,
} from "@vlsi-studio/shared-types";
import { z } from "zod";

export class VlsiApiError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly requestId?: string | null;
  public readonly details?: Record<string, unknown> | null;

  constructor(
    status: number,
    code: string,
    message: string,
    requestId?: string | null,
    details?: Record<string, unknown> | null,
  ) {
    super(message);
    this.name = "VlsiApiError";
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.details = details;
  }
}

export interface Paginated<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export interface VlsiApiClientOptions {
  baseUrl: string;
  wsBaseUrl?: string;
  fetchImpl?: typeof fetch;
}

export class VlsiApiClient {
  private readonly baseUrl: string;
  private readonly wsBaseUrl: string;
  private readonly fetchImpl: typeof fetch;
  private refreshPromise: Promise<boolean> | null = null;
  private authEpoch = 0;

  constructor(options: VlsiApiClientOptions) {
    this.baseUrl = options.baseUrl.replace(/\/+$/, "");
    this.wsBaseUrl = (options.wsBaseUrl ?? this.baseUrl.replace(/^http/i, "ws")).replace(
      /\/+$/,
      "",
    );
    this.fetchImpl = options.fetchImpl ?? ((input, init) => fetch(input, init));
  }

  private apiUrl(path: string): string {
    return `${this.baseUrl}/api/v1${path.startsWith("/") ? path : `/${path}`}`;
  }

  private async tryRefresh(): Promise<boolean> {
    if (!this.refreshPromise) {
      const refreshEpoch = this.authEpoch;
      const promise = Promise.resolve()
        .then(() =>
          this.fetchImpl(this.apiUrl("/auth/refresh"), {
            method: "POST",
            credentials: "include",
            headers: { "X-Requested-With": "VLSI-Studio" },
          }),
        )
        .then((res) => res.ok && this.authEpoch === refreshEpoch)
        .catch(() => false)
        .finally(() => {
          if (this.refreshPromise === promise) {
            this.refreshPromise = null;
          }
        });
      this.refreshPromise = promise;
    }
    return this.refreshPromise;
  }

  private async fetchWithAuthRetry(
    url: string,
    init: RequestInit = {},
    allowRefresh = true,
    _retried = false,
  ): Promise<Response> {
    const headers = new Headers(init.headers);
    if (!headers.has("X-Requested-With")) {
      headers.set("X-Requested-With", "VLSI-Studio");
    }
    if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }

    const reqEpoch = this.authEpoch;
    const res = await this.fetchImpl(url, {
      ...init,
      headers,
      credentials: "include",
    });

    if (res.status === 401 && allowRefresh && !_retried && reqEpoch === this.authEpoch) {
      const refreshed = await this.tryRefresh();
      if (refreshed && reqEpoch === this.authEpoch) {
        return this.fetchWithAuthRetry(url, init, false, true);
      }
    }

    return res;
  }

  private async throwApiError(res: Response, fallbackMessage?: string): Promise<never> {
    let body: unknown = null;
    try {
      body = await res.json();
    } catch {
      // non-JSON response
    }
    const parsed = ApiErrorResponseSchema.safeParse(body);
    if (parsed.success) {
      throw new VlsiApiError(
        res.status,
        parsed.data.error.code,
        parsed.data.error.message,
        parsed.data.error.request_id,
        parsed.data.error.details,
      );
    }
    throw new VlsiApiError(
      res.status,
      `HTTP_${res.status}`,
      fallbackMessage ?? (res.statusText || "Request failed"),
    );
  }

  private async request<T>(
    path: string,
    schema: z.ZodType<T, unknown>,
    init: RequestInit = {},
    allowRefresh = true,
  ): Promise<T> {
    const normalizedPath = `/${path.replace(/^\/+/, "")}`;
    const rawPathOnly = normalizedPath.split(/[?#]/)[0] ?? normalizedPath;
    const canonicalPath = rawPathOnly.replace(/\/+/g, "/").replace(/\/$/, "") || "/";
    const resolvedPath = new URL(canonicalPath, "http://localhost").pathname;

    const canRefreshPath = !resolvedPath.startsWith("/auth/") || resolvedPath === "/auth/me";
    const res = await this.fetchWithAuthRetry(
      this.apiUrl(normalizedPath),
      init,
      allowRefresh && canRefreshPath,
    );

    if (!res.ok) {
      await this.throwApiError(res);
    }

    if (res.status === 204) {
      return schema.parse(undefined);
    }

    const data: unknown = await res.json();
    return schema.parse(data);
  }

  // Health
  health(): Promise<HealthResponse> {
    return this.request("/health", HealthResponseSchema, {}, false);
  }

  readiness(): Promise<ReadinessResponse> {
    return this.request("/health/ready", ReadinessResponseSchema, {}, false);
  }

  // Auth
  async register(input: { email: string; password: string; full_name: string }): Promise<User> {
    const user = await this.request(
      "/auth/register",
      UserSchema,
      { method: "POST", body: JSON.stringify(input) },
      false,
    );
    this.authEpoch += 1;
    this.refreshPromise = null;
    return user;
  }

  async login(input: { email: string; password: string }): Promise<User> {
    const user = await this.request(
      "/auth/login",
      UserSchema,
      { method: "POST", body: JSON.stringify(input) },
      false,
    );
    this.authEpoch += 1;
    this.refreshPromise = null;
    return user;
  }

  logout(): Promise<void> {
    this.authEpoch += 1;
    this.refreshPromise = null;
    return this.request("/auth/logout", z.undefined(), { method: "POST" }, false);
  }

  me(): Promise<User> {
    return this.request("/auth/me", UserSchema);
  }

  // Dashboard
  dashboardSummary(): Promise<DashboardSummary> {
    return this.request("/dashboard/summary", DashboardSummarySchema);
  }

  // Organizations
  listOrganizations(page = 1, pageSize = 50): Promise<Paginated<Organization>> {
    return this.request(
      `/organizations?page=${page}&page_size=${pageSize}`,
      paginatedSchema(OrganizationSchema),
    );
  }

  createOrganization(input: {
    name: string;
    slug?: string;
    description?: string;
  }): Promise<Organization> {
    return this.request("/organizations", OrganizationSchema, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  getOrganization(orgId: string): Promise<Organization> {
    return this.request(`/organizations/${orgId}`, OrganizationSchema);
  }

  listOrganizationMembers(orgId: string): Promise<OrganizationMember[]> {
    return this.request(`/organizations/${orgId}/members`, z.array(OrganizationMemberSchema));
  }

  addOrganizationMember(
    orgId: string,
    input: { email: string; role: Role },
  ): Promise<OrganizationMember> {
    return this.request(`/organizations/${orgId}/members`, OrganizationMemberSchema, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  // Projects
  listProjects(params?: {
    organization_id?: string;
    search?: string;
    page?: number;
    page_size?: number;
  }): Promise<Paginated<Project>> {
    const qs = new URLSearchParams();
    if (params?.organization_id) qs.set("organization_id", params.organization_id);
    if (params?.search) qs.set("search", params.search);
    qs.set("page", String(params?.page ?? 1));
    qs.set("page_size", String(params?.page_size ?? 20));
    return this.request(`/projects?${qs.toString()}`, paginatedSchema(ProjectSchema));
  }

  createProject(input: {
    organization_id: string;
    name: string;
    description?: string;
    top_module?: string;
    default_pdk_id?: string | null;
    visibility?: ProjectVisibility;
  }): Promise<Project> {
    return this.request("/projects", ProjectSchema, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  getProject(projectId: string): Promise<Project> {
    return this.request(`/projects/${projectId}`, ProjectSchema);
  }

  updateProject(
    projectId: string,
    input: {
      name?: string;
      description?: string | null;
      top_module?: string | null;
      visibility?: ProjectVisibility;
      default_pdk_id?: string | null;
    },
  ): Promise<Project> {
    return this.request(`/projects/${projectId}`, ProjectSchema, {
      method: "PATCH",
      body: JSON.stringify(input),
    });
  }

  deleteProject(projectId: string): Promise<void> {
    return this.request(`/projects/${projectId}`, z.undefined(), { method: "DELETE" });
  }

  // Revisions
  listRevisions(projectId: string, page = 1, pageSize = 50): Promise<Paginated<DesignRevision>> {
    return this.request(
      `/projects/${projectId}/revisions?page=${page}&page_size=${pageSize}`,
      paginatedSchema(DesignRevisionSchema),
    );
  }

  createRevision(
    projectId: string,
    input: {
      label: string;
      description?: string;
      parent_revision_id?: string | null;
      auto_seal?: boolean;
    },
  ): Promise<DesignRevision> {
    return this.request(`/projects/${projectId}/revisions`, DesignRevisionSchema, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  getRevision(revisionId: string): Promise<DesignRevision> {
    return this.request(`/revisions/${revisionId}`, DesignRevisionSchema);
  }

  sealRevision(revisionId: string): Promise<DesignRevision> {
    return this.request(`/revisions/${revisionId}/seal`, DesignRevisionSchema, {
      method: "POST",
    });
  }

  // Files
  listRevisionFiles(revisionId: string): Promise<Paginated<SourceFile>> {
    return this.request(`/revisions/${revisionId}/files`, paginatedSchema(SourceFileSchema));
  }

  uploadRevisionFile(
    revisionId: string,
    input: { file: File; relative_path?: string; file_kind?: string },
  ): Promise<SourceFile> {
    const form = new FormData();
    form.append("file", input.file);
    if (input.relative_path) form.append("relative_path", input.relative_path);
    if (input.file_kind) form.append("file_kind", input.file_kind);
    return this.request(`/revisions/${revisionId}/files`, SourceFileSchema, {
      method: "POST",
      body: form,
    });
  }

  getFileMetadata(fileId: string): Promise<SourceFile> {
    return this.request(`/files/${fileId}`, SourceFileSchema);
  }

  private async fetchTextContent(
    path: string,
    errorMessage: string,
  ): Promise<{ content: string; sha256: string | null }> {
    const res = await this.fetchWithAuthRetry(this.apiUrl(path), {
      headers: { "X-Requested-With": "VLSI-Studio" },
    });
    if (!res.ok) {
      await this.throwApiError(res, errorMessage);
    }
    return {
      content: await res.text(),
      sha256: res.headers.get("X-Content-SHA256"),
    };
  }

  async fetchFileContent(fileId: string): Promise<{ content: string; sha256: string | null }> {
    return this.fetchTextContent(`/files/${fileId}/download`, "Failed to download file");
  }

  fileDownloadUrl(fileId: string): string {
    return this.apiUrl(`/files/${fileId}/download`);
  }

  artifactDownloadUrl(artifactId: string): string {
    return this.apiUrl(`/artifacts/${artifactId}/download`);
  }

  // PDKs
  listPdks(): Promise<PdkConfiguration[]> {
    return this.request("/pdks", z.array(PdkConfigurationSchema));
  }

  // Jobs
  listJobs(params?: {
    project_id?: string;
    status?: string;
    page?: number;
    page_size?: number;
  }): Promise<Paginated<EdaJob>> {
    const qs = new URLSearchParams();
    if (params?.project_id) qs.set("project_id", params.project_id);
    if (params?.status) qs.set("status", params.status);
    qs.set("page", String(params?.page ?? 1));
    qs.set("page_size", String(params?.page_size ?? 25));
    return this.request(`/jobs?${qs.toString()}`, paginatedSchema(EdaJobSchema));
  }

  submitJob(input: {
    project_id: string;
    revision_id: string;
    job_type: JobType;
    idempotency_key?: string;
    timeout_seconds?: number;
    config_json?: Record<string, unknown>;
    target_worker_type?: "CLOUD" | "SELF_HOSTED";
  }): Promise<EdaJob> {
    return this.request("/jobs", EdaJobSchema, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  getJob(jobId: string): Promise<EdaJob> {
    return this.request(`/jobs/${jobId}`, EdaJobSchema);
  }

  cancelJob(jobId: string): Promise<EdaJob> {
    return this.request(`/jobs/${jobId}/cancel`, EdaJobSchema, { method: "POST" });
  }

  listJobEvents(jobId: string): Promise<JobEvent[]> {
    return this.request(`/jobs/${jobId}/events`, z.array(JobEventSchema));
  }

  listJobArtifacts(jobId: string): Promise<Artifact[]> {
    return this.request(`/jobs/${jobId}/artifacts`, z.array(ArtifactSchema));
  }

  async fetchArtifactContent(
    artifactId: string,
  ): Promise<{ content: string; sha256: string | null }> {
    return this.fetchTextContent(
      `/artifacts/${artifactId}/download`,
      "Failed to download artifact",
    );
  }

  // Workers
  listWorkers(): Promise<Worker[]> {
    return this.request("/workers", z.array(WorkerSchema));
  }

  provisionSelfHostedWorker(input: {
    organization_id: string;
    name: string;
    hostname: string;
    supported_pdks_json?: string[];
    labels_json?: Record<string, string>;
  }): Promise<WorkerProvisionResponse> {
    return this.request("/workers/provision", WorkerProvisionResponseSchema, {
      method: "POST",
      body: JSON.stringify(input),
    });
  }

  // Audit logs
  listAuditLogs(organizationId: string, page = 1, pageSize = 25): Promise<Paginated<AuditLog>> {
    return this.request(
      `/organizations/${organizationId}/audit-logs?page=${page}&page_size=${pageSize}`,
      paginatedSchema(AuditLogSchema),
    );
  }

  // WebSocket live stream
  connectJobStream(
    jobId: string,
    onMessage: (msg: WsMessage) => void,
    onStateChange?: (state: "connecting" | "open" | "closed" | "error") => void,
  ): () => void {
    const url = `${this.wsBaseUrl}/api/v1/ws/jobs/${encodeURIComponent(jobId)}`;
    onStateChange?.("connecting");
    const ws = new WebSocket(url);
    ws.onopen = () => onStateChange?.("open");
    ws.onmessage = (event) => {
      try {
        const parsed = WsMessageSchema.safeParse(JSON.parse(String(event.data)));
        if (parsed.success) {
          onMessage(parsed.data);
        }
      } catch {
        // Ignore malformed frame
      }
    };
    ws.onerror = () => onStateChange?.("error");
    ws.onclose = () => onStateChange?.("closed");
    return () => {
      if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
        ws.close();
      }
    };
  }

  connectDashboardStream(
    onMessage: (msg: WsMessage) => void,
    onStateChange?: (state: "connecting" | "open" | "closed" | "error") => void,
  ): () => void {
    const url = `${this.wsBaseUrl}/api/v1/ws/events`;
    onStateChange?.("connecting");
    const ws = new WebSocket(url);
    ws.onopen = () => onStateChange?.("open");
    ws.onmessage = (event) => {
      try {
        const parsed = WsMessageSchema.safeParse(JSON.parse(String(event.data)));
        if (parsed.success) {
          onMessage(parsed.data);
        }
      } catch {
        // Ignore malformed frame
      }
    };
    ws.onerror = () => onStateChange?.("error");
    ws.onclose = () => onStateChange?.("closed");
    return () => {
      if (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING) {
        ws.close();
      }
    };
  }
}
