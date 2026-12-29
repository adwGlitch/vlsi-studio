import { z } from "zod";

export const RoleSchema = z.enum(["OWNER", "ADMIN", "ENGINEER", "VIEWER"]);
export type Role = z.infer<typeof RoleSchema>;

export const ProjectVisibilitySchema = z.enum(["PRIVATE", "ORGANIZATION"]);
export type ProjectVisibility = z.infer<typeof ProjectVisibilitySchema>;

export const RevisionStatusSchema = z.enum(["OPEN", "SEALED"]);
export type RevisionStatus = z.infer<typeof RevisionStatusSchema>;

export const WorkerTypeSchema = z.enum(["CLOUD", "SELF_HOSTED"]);
export type WorkerType = z.infer<typeof WorkerTypeSchema>;

export const WorkerStatusSchema = z.enum(["ONLINE", "BUSY", "DEGRADED", "OFFLINE", "DRAINING"]);
export type WorkerStatus = z.infer<typeof WorkerStatusSchema>;

export const JobTypeSchema = z.enum([
  "REFERENCE",
  "SIMULATION",
  "SYNTHESIS",
  "VERIFICATION",
  "PHYSICAL_DESIGN",
]);
export type JobType = z.infer<typeof JobTypeSchema>;

export const JobStatusSchema = z.enum([
  "QUEUED",
  "CLAIMED",
  "RUNNING",
  "SUCCESS",
  "FAILED",
  "CANCELLED",
  "TIMEOUT",
]);
export type JobStatus = z.infer<typeof JobStatusSchema>;

export const JobEventTypeSchema = z.enum([
  "QUEUED",
  "CLAIMED",
  "STARTED",
  "PROGRESS",
  "LOG",
  "RETRY",
  "CANCEL_REQUESTED",
  "CANCELLED",
  "COMPLETED",
  "FAILED",
  "TIMEOUT",
  "WORKER_LOST",
]);
export type JobEventType = z.infer<typeof JobEventTypeSchema>;

export const LogLevelSchema = z.enum(["DEBUG", "INFO", "WARNING", "ERROR"]);
export type LogLevel = z.infer<typeof LogLevelSchema>;

export const ApiErrorDetailSchema = z.object({
  code: z.string(),
  message: z.string(),
  request_id: z.string().nullable().optional(),
  details: z.record(z.string(), z.unknown()).nullable().optional(),
});

export const ApiErrorResponseSchema = z.object({
  error: ApiErrorDetailSchema,
});
export type ApiErrorResponse = z.infer<typeof ApiErrorResponseSchema>;

export function paginatedSchema<T extends z.ZodTypeAny>(itemSchema: T) {
  return z.object({
    items: z.array(itemSchema),
    total: z.number().int().nonnegative(),
    page: z.number().int().positive(),
    page_size: z.number().int().positive(),
  });
}

export const UserSchema = z.object({
  id: z.string().uuid(),
  email: z.string().email(),
  full_name: z.string(),
  is_active: z.boolean(),
  is_verified: z.boolean(),
  last_login_at: z.string().nullable(),
  created_at: z.string(),
});
export type User = z.infer<typeof UserSchema>;

export const OrganizationSchema = z.object({
  id: z.string().uuid(),
  name: z.string(),
  slug: z.string(),
  description: z.string().nullable(),
  settings_json: z.record(z.string(), z.unknown()).default({}),
  my_role: RoleSchema.nullable().optional(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type Organization = z.infer<typeof OrganizationSchema>;

export const OrganizationMemberSchema = z.object({
  id: z.string().uuid(),
  organization_id: z.string().uuid(),
  user_id: z.string().uuid(),
  email: z.string().email(),
  full_name: z.string(),
  role: RoleSchema,
  created_at: z.string(),
});
export type OrganizationMember = z.infer<typeof OrganizationMemberSchema>;

export const PdkConfigurationSchema = z.object({
  id: z.string().uuid(),
  organization_id: z.string().uuid().nullable(),
  name: z.string(),
  slug: z.string(),
  process_node_nm: z.number().int().nullable(),
  version: z.string(),
  source_repo: z.string().nullable(),
  license_spdx: z.string().nullable(),
  is_private: z.boolean(),
  is_local_only: z.boolean(),
  config_json: z.record(z.string(), z.unknown()).default({}),
  created_at: z.string(),
});
export type PdkConfiguration = z.infer<typeof PdkConfigurationSchema>;

export const ProjectSchema = z.object({
  id: z.string().uuid(),
  organization_id: z.string().uuid(),
  name: z.string(),
  slug: z.string(),
  description: z.string().nullable(),
  top_module: z.string().nullable(),
  default_pdk_id: z.string().uuid().nullable(),
  visibility: ProjectVisibilitySchema,
  settings_json: z.record(z.string(), z.unknown()).default({}),
  created_by: z.string().uuid(),
  my_role: RoleSchema.nullable().optional(),
  revision_count: z.number().int().nonnegative().optional(),
  job_count: z.number().int().nonnegative().optional(),
  archived_at: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type Project = z.infer<typeof ProjectSchema>;

export const SourceFileSchema = z.object({
  id: z.string().uuid(),
  revision_id: z.string().uuid(),
  project_id: z.string().uuid(),
  relative_path: z.string(),
  file_kind: z.string(),
  content_type: z.string(),
  size_bytes: z.number().int().nonnegative(),
  sha256_hash: z.string(),
  created_at: z.string(),
});
export type SourceFile = z.infer<typeof SourceFileSchema>;

export const DesignRevisionSchema = z.object({
  id: z.string().uuid(),
  project_id: z.string().uuid(),
  revision_number: z.number().int().positive(),
  label: z.string(),
  description: z.string().nullable(),
  status: RevisionStatusSchema,
  manifest_hash: z.string().nullable(),
  manifest_json: z.record(z.string(), z.unknown()).default({}),
  parent_revision_id: z.string().uuid().nullable(),
  created_by: z.string().uuid(),
  sealed_at: z.string().nullable(),
  created_at: z.string(),
  file_count: z.number().int().nonnegative().optional(),
});
export type DesignRevision = z.infer<typeof DesignRevisionSchema>;

export const WorkerSchema = z.object({
  id: z.string().uuid(),
  organization_id: z.string().uuid().nullable(),
  name: z.string(),
  hostname: z.string(),
  worker_type: WorkerTypeSchema,
  status: WorkerStatusSchema,
  version: z.string(),
  capabilities_json: z.record(z.string(), z.unknown()).default({}),
  resources_json: z.record(z.string(), z.unknown()).default({}),
  supported_pdks_json: z.array(z.string()).default([]),
  labels_json: z.record(z.string(), z.string()).default({}),
  last_heartbeat_at: z.string().nullable(),
  registered_at: z.string(),
  updated_at: z.string(),
});
export type Worker = z.infer<typeof WorkerSchema>;

export const WorkerProvisionResponseSchema = z.object({
  worker: WorkerSchema,
  worker_token: z.string(),
});
export type WorkerProvisionResponse = z.infer<typeof WorkerProvisionResponseSchema>;

export const EdaJobSchema = z.object({
  id: z.string().uuid(),
  organization_id: z.string().uuid(),
  project_id: z.string().uuid(),
  revision_id: z.string().uuid(),
  submitted_by: z.string().uuid(),
  worker_id: z.string().uuid().nullable(),
  job_type: JobTypeSchema,
  status: JobStatusSchema,
  idempotency_key: z.string().nullable(),
  payload_json: z.record(z.string(), z.unknown()).default({}),
  config_json: z.record(z.string(), z.unknown()).default({}),
  result_json: z.record(z.string(), z.unknown()).nullable(),
  error_code: z.string().nullable(),
  error_message: z.string().nullable(),
  retry_count: z.number().int().nonnegative(),
  max_retries: z.number().int().nonnegative(),
  timeout_seconds: z.number().int().positive(),
  lease_expires_at: z.string().nullable(),
  queued_at: z.string(),
  claimed_at: z.string().nullable(),
  started_at: z.string().nullable(),
  finished_at: z.string().nullable(),
  created_at: z.string(),
  updated_at: z.string(),
});
export type EdaJob = z.infer<typeof EdaJobSchema>;

export const JobEventSchema = z.object({
  id: z.string().uuid(),
  job_id: z.string().uuid(),
  sequence_number: z.number().int().positive(),
  event_type: JobEventTypeSchema,
  level: LogLevelSchema,
  message: z.string(),
  payload_json: z.record(z.string(), z.unknown()).default({}),
  worker_id: z.string().uuid().nullable(),
  created_at: z.string(),
});
export type JobEvent = z.infer<typeof JobEventSchema>;

export const ArtifactSchema = z.object({
  id: z.string().uuid(),
  job_id: z.string().uuid(),
  project_id: z.string().uuid(),
  organization_id: z.string().uuid(),
  name: z.string(),
  artifact_type: z.string(),
  content_type: z.string(),
  size_bytes: z.number().int().nonnegative(),
  sha256_hash: z.string(),
  metadata_json: z.record(z.string(), z.unknown()).default({}),
  created_at: z.string(),
});
export type Artifact = z.infer<typeof ArtifactSchema>;

export const AuditLogSchema = z.object({
  id: z.string().uuid(),
  organization_id: z.string().uuid().nullable(),
  actor_user_id: z.string().uuid().nullable(),
  actor_worker_id: z.string().uuid().nullable(),
  action: z.string(),
  resource_type: z.string(),
  resource_id: z.string().nullable(),
  status: z.enum(["SUCCESS", "DENIED", "FAILURE"]),
  request_id: z.string().nullable(),
  details_json: z.record(z.string(), z.unknown()).default({}),
  created_at: z.string(),
});
export type AuditLog = z.infer<typeof AuditLogSchema>;

export const HealthResponseSchema = z.object({
  status: z.string(),
  service: z.string(),
  version: z.string(),
  environment: z.string(),
  timestamp: z.string(),
});
export type HealthResponse = z.infer<typeof HealthResponseSchema>;

export const ReadinessDependencySchema = z.object({
  status: z.enum(["ok", "degraded", "error"]),
  backend: z.string().optional(),
  detail: z.string().nullable().optional(),
});

export const ReadinessResponseSchema = z.object({
  status: z.enum(["ready", "not_ready"]),
  dependencies: z.record(z.string(), ReadinessDependencySchema),
  timestamp: z.string(),
});
export type ReadinessResponse = z.infer<typeof ReadinessResponseSchema>;

export const DashboardSummarySchema = z.object({
  total_projects: z.number().int().nonnegative(),
  total_revisions: z.number().int().nonnegative(),
  total_jobs: z.number().int().nonnegative(),
  jobs_by_status: z.record(z.string(), z.number().int().nonnegative()),
  workers_online: z.number().int().nonnegative(),
  workers_total: z.number().int().nonnegative(),
  recent_projects: z.array(ProjectSchema),
  recent_jobs: z.array(EdaJobSchema),
  workers: z.array(WorkerSchema),
});
export type DashboardSummary = z.infer<typeof DashboardSummarySchema>;

export const WsMessageSchema = z.object({
  channel: z.enum(["job", "worker", "system"]),
  event: z.string(),
  job_id: z.string().uuid().optional(),
  worker_id: z.string().uuid().optional(),
  status: z.string().optional(),
  sequence_number: z.number().int().optional(),
  level: LogLevelSchema.optional(),
  message: z.string().optional(),
  payload: z.record(z.string(), z.unknown()).optional(),
  timestamp: z.string(),
});
export type WsMessage = z.infer<typeof WsMessageSchema>;
