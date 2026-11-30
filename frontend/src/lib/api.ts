export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8100").replace(/\/$/, "");
const V1 = `${API_URL}/api/v1`;

export type JobStatus = "queued" | "running" | "paused" | "completed" | "failed" | "cancelled";
export type TaskStatus = "pending" | "queued" | "running" | "completed" | "dead" | "cancelled";
export type TaskKind = "transcode" | "video_segment" | "audio" | "assemble";
export type Strategy = "single" | "segmented";
export type Mode = "economy" | "balanced" | "turbo";
export type PriorityName = "low" | "normal" | "high";
export const PRIORITY_LABEL = ["Low", "Normal", "High"] as const;

export interface Media {
  id: string;
  kind: "upload" | "output";
  original_filename: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  duration_s: number | null;
  width: number | null;
  height: number | null;
  fps: number | null;
  video_codec: string | null;
  audio_codec: string | null;
  bit_rate: number | null;
  format_name: string | null;
  video_frames?: number | null;
  created_at: string;
  probe?: Record<string, unknown>;
}

export interface CompressParams {
  crf: number;
  preset: "ultrafast" | "superfast" | "veryfast" | "faster" | "fast" | "medium" | "slow";
  max_height: 240 | 360 | 480 | 720 | 1080 | null;
  audio_bitrate_k: 64 | 96 | 128 | 160;
}

export interface JobEvent {
  id: number;
  ts: string;
  kind: string;
  message: string;
  data: Record<string, unknown>;
}

export interface Task {
  id: string;
  kind: TaskKind;
  seq: number;
  status: TaskStatus;
  params: { start_frame?: number; frame_count?: number; rate?: string; segments?: number; total_frames?: number };
  weight: number;
  progress: number;
  attempts: number;
  max_attempts: number;
  worker_id: string | null;
  error: string | null;
  available_at: string;
  output_bytes: number | null;
  output_frames: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface DeadTask extends Task {
  job_id: string;
}

export type TaskCounts = Record<TaskStatus | "total", number>;

export interface Job {
  id: string;
  type: JobType;
  status: JobStatus;
  strategy: Strategy;
  segment_seconds: number | null;
  total_frames: number | null;
  mode: Mode;
  priority: 0 | 1 | 2;
  deadline_at: string | null;
  max_parallel: number;
  params: CompressParams;
  progress: number;
  task_counts: TaskCounts;
  workers: string[];
  cancel_requested: boolean;
  error: string | null;
  input_asset_id: string;
  output_asset_id: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  input_asset: Media | null;
  output_asset: Media | null;
  predicted_s?: number | null;
  batch_id?: string | null;
}

export interface JobDetail extends Job {
  events: JobEvent[];
  tasks: Task[];
}

export interface WorkerInfo {
  id: string;
  hostname: string;
  state: "idle" | "busy" | "stopping";
  current_task: string;
  current_kind: TaskKind | "";
  current_job: string;
  tasks_completed: string;
  tasks_failed: string;
  ffmpeg_threads: string;
  started_at: string;
  last_seen: string;
  ttl_s: number;
}

export interface Overview {
  jobs: Record<JobStatus, number>;
  tasks: Record<TaskStatus, number>;
  queue: { length: number };
  workers: { total: number; busy: number; idle: number; items: WorkerInfo[] };
  storage: {
    scope: string;
    volume: { total_bytes: number; used_bytes: number; free_bytes: number };
    rendergrid_bytes: { upload: number; output: number };
    rendergrid_files: { upload: number; output: number };
  };
  ai: {
    reachable: boolean;
    latency_ms?: number;
    model: string;
    model_installed?: boolean;
    error?: string;
    latency?: AIStatus["latency"];
  };
  recent_completions: {
    job_id: string;
    finished_at: string;
    elapsed_s: number | null;
    input_bytes: number;
    output_bytes: number | null;
  }[];
  recent_events: { ts: string; kind: string; message: string; job_id: string }[];
  cluster: {
    controller_online: boolean;
    desired?: number;
    active?: number;
    demand?: number;
    summary?: string;
    vm?: VmStats;
    host?: { available: boolean; reason: string };
    containers?: ContainerStats[];
  };
}

export interface VmStats {
  mem_total: number | null;
  mem_available: number | null;
  cpu_pct: number | null;
}

export interface ContainerStats {
  name: string;
  service: string | null;
  cpu_pct: number | null;
  mem_bytes: number | null;
  mem_limit: number | null;
}

export interface ClusterWorker {
  container: string;
  name: string;
  state: string;
  health: "healthy" | "starting" | "unhealthy" | "draining" | "stopped";
  worker_id: string | null;
  activity: string | null;
  current_task: string | null;
  current_kind: TaskKind | null;
  current_job: string | null;
  tasks_completed: number;
  tasks_failed: number;
  created_at: string;
  cpu_pct: number | null;
  mem_bytes: number | null;
  mem_limit: number | null;
}

export interface ClusterEvent {
  id: number;
  ts: string;
  kind: string;
  container: string | null;
  message: string;
  data: Record<string, unknown>;
}

export interface Policy {
  autoscale: boolean;
  min_workers: number;
  max_workers: number;
}

export interface Cluster {
  controller_online: boolean;
  state: {
    ts: string;
    controller: { started_at: string; tick_seconds: number };
    policy: Policy;
    desired: number;
    active: number;
    demand: number;
    runnable_tasks: number;
    running_tasks: number;
    summary: string;
    holding: string[];
    workers: ClusterWorker[];
    containers: ContainerStats[];
    vm: VmStats;
    host: { available: boolean; reason: string };
  } | null;
  policy: Policy & { hard_max: number; updated_at: string };
  events: ClusterEvent[];
}

export interface MetricSeries {
  bucket_seconds: number;
  vm: { t: string; cpu_pct: number | null; mem_bytes: number | null; mem_total: number | null }[];
  cluster: { t: string; active: number | null; desired: number | null; demand: number | null; runnable: number | null }[];
  containers: Record<string, { t: string; cpu_pct: number | null; mem_bytes: number | null }[]>;
}

export interface SchedulerJob {
  rank: number;
  job_id: string;
  status: JobStatus;
  strategy: Strategy;
  mode: Mode;
  priority: 0 | 1 | 2;
  deadline_at: string | null;
  max_parallel: number;
  created_at: string;
  source: string | null;
  tasks: Record<"pending" | "queued" | "running" | "completed" | "dead", number>;
  remaining_frames: number;
  estimate_seconds: number | null;
  estimated_finish: string | null;
  at_risk: boolean | null;
}

export interface SchedulerQueue {
  jobs: SchedulerJob[];
  demand: number;
  runnable_tasks: number;
  running_tasks: number;
  fps_per_worker: number | null;
  ordering: string;
}

export interface JobOptions {
  strategy: Strategy;
  segment_seconds: number;
  mode: Mode;
  priority: PriorityName;
  deadline_minutes: number | null;
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

/** Sent on every request. The API refuses cookie-authenticated writes without it, and a page on
 *  another origin cannot add it without passing CORS — this is the CSRF guard. */
export const GUARD_HEADER = { "X-RenderGrid-Request": "1" } as const;

/** Fired on any 401 so the auth provider can send the user to the sign-in page. */
export const UNAUTHORIZED_EVENT = "rg:unauthorized";

function signedOut(status: number) {
  if (status === 401 && typeof window !== "undefined") window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${V1}${path}`, {
      cache: "no-store",
      credentials: "include",
      ...init,
      headers: { ...GUARD_HEADER, ...(init?.headers || {}) },
    });
  } catch {
    throw new ApiError(0, `Cannot reach the RenderGrid API at ${API_URL}`);
  }
  if (!res.ok) {
    signedOut(res.status);
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* non-JSON error */
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return undefined as T;
  const type = res.headers.get("content-type") || "";
  return (type.includes("json") ? res.json() : res.text()) as Promise<T>;
}

export const api = {
  overview: () => request<Overview>("/system/overview"),
  listMedia: () => request<Media[]>("/media?kind=upload"),
  media: (id: string) => request<Media>(`/media/${id}`),
  deleteMedia: (id: string) => request<void>(`/media/${id}`, { method: "DELETE" }),
  listJobs: (q: { status?: JobStatus; input_asset_id?: string } = {}) => {
    const params = new URLSearchParams(Object.entries(q).filter(([, v]) => v) as [string, string][]);
    return request<Job[]>(`/jobs${params.size ? `?${params}` : ""}`);
  },
  job: (id: string) => request<JobDetail>(`/jobs/${id}`),
  jobLog: (id: string) => request<string>(`/jobs/${id}/log?lines=120`),
  /** Any job type with its own parameters (validated server-side against the type's allowlist). */
  createJobRaw: (body: { type: JobType; input_asset_id: string; params: Record<string, unknown> }) =>
    request<Job>("/jobs", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
  createJob: (input_asset_id: string, params: CompressParams, opts: JobOptions) =>
    request<Job>("/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type: "compress", input_asset_id, params, ...opts }),
    }),
  cluster: () => request<Cluster>("/cluster"),
  setPolicy: (p: Policy) =>
    request<Policy>("/cluster/policy", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(p),
    }),
  metrics: (minutes = 15) => request<MetricSeries>(`/metrics?minutes=${minutes}`),
  schedulerQueue: () => request<SchedulerQueue>("/scheduler/queue"),
  cancelJob: (id: string) => request<JobDetail>(`/jobs/${id}/cancel`, { method: "POST" }),
  pauseJob: (id: string) => request<JobDetail>(`/jobs/${id}/pause`, { method: "POST" }),
  resumeJob: (id: string) => request<JobDetail>(`/jobs/${id}/resume`, { method: "POST" }),
  retryJob: (id: string) => request<JobDetail>(`/jobs/${id}/retry`, { method: "POST" }),
  deadTasks: () => request<DeadTask[]>("/tasks/dead"),
};

export const contentUrl = (id: string, download = false) =>
  `${V1}/media/${id}/content${download ? "?download=true" : ""}`;

/** Upload with real byte-level progress (fetch does not expose upload progress). */
export function uploadMedia(file: File, onProgress: (fraction: number) => void): Promise<Media> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `${V1}/media`);
    xhr.withCredentials = true;
    xhr.setRequestHeader("X-RenderGrid-Request", "1");
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let body: { detail?: string } & Partial<Media> = {};
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status === 201) resolve(body as Media);
      else {
        signedOut(xhr.status);
        reject(new ApiError(xhr.status, body.detail || `Upload failed (${xhr.status})`));
      }
    };
    xhr.onerror = () => reject(new ApiError(0, `Cannot reach the RenderGrid API at ${API_URL}`));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}

// ---- Phase 4: media operations, workflows, local AI --------------------------------------------

export type JobType =
  | "compress" | "trim" | "extract_audio" | "thumbnail" | "transcribe" | "subtitles"
  | "convert" | "watermark" | "hls" | "quality" | "scenes" | "highlights" | "short";

export const createOperation = (input_asset_id: string, type: Exclude<JobType, "compress">, params: Record<string, unknown>) =>
  request<Job>("/jobs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ type, input_asset_id, params }),
  });

export interface WorkflowStepIn {
  id: string;
  op: JobType | "unsupported";
  input: string;
  params: Record<string, unknown>;
  note?: string;
  requested?: string;
}

export interface WorkflowIn {
  name: string;
  mode: Mode;
  steps: WorkflowStepIn[];
}

export interface Issue {
  step: string | null;
  message: string;
}

export interface WorkflowPlan {
  workflow: WorkflowIn | null;
  validation: {
    valid: boolean;
    errors: Issue[];
    warnings: Issue[];
    order?: string[];
    outputs?: Record<string, { kind: "video" | "audio" | "image"; duration_s: number | null; height: number | null; has_audio: boolean }>;
  };
  estimate: {
    mode: Mode;
    max_parallel: number;
    steps: { step: string; op: string; seconds: number | null }[];
    total_seconds: number | null;
    basis: string;
    note: string;
  } | null;
  interaction_id?: string;
  latency_ms?: number;
  model?: string;
}

export interface WorkflowRunStep {
  step_id: string;
  op: JobType;
  input: string;
  params: Record<string, unknown>;
  status: "waiting" | "running" | "completed" | "failed" | "cancelled";
  job_id: string | null;
  job_status: JobStatus | null;
  progress: number;
  error: string | null;
  output: Media | null;
}

export interface WorkflowRun {
  id: string;
  name: string;
  origin: "ai" | "manual";
  prompt: string | null;
  status: "running" | "completed" | "failed" | "cancelled";
  error: string | null;
  dag: WorkflowIn;
  estimate: WorkflowPlan["estimate"];
  input_asset_id: string;
  created_at: string;
  finished_at: string | null;
  steps: WorkflowRunStep[];
  progress: number;
  steps_done: number;
}

export interface AIStatus {
  reachable: boolean;
  model: string;
  model_installed: boolean;
  model_loaded: boolean;
  num_ctx: number;
  keep_alive: string;
  max_concurrent: number;
  latency: {
    window_hours: number;
    by_kind: Record<string, { calls: number; median_ms: number | null; max_ms: number | null }>;
    not_ok: Record<string, number>;
    last: { kind: string; latency_ms: number; ts: string } | null;
  };
}

export interface AIModel {
  name: string;
  size_bytes: number | null;
  family: string | null;
  parameters: string | null;
  quantization: string | null;
  status: "enabled" | "disabled" | "excluded" | "not approved";
  note: string;
  active: boolean;
  loaded: boolean;
  loaded_bytes: number | null;
  expires_at: string | null;
}

export interface ProposedAction {
  id: string;
  type: string;
  summary: string;
  reason: string;
  status?: string;
  result?: string | null;
}

export interface Diagnosis {
  summary: string;
  likely_cause: string;
  evidence: { text: string; found_in_data: boolean }[];
  suggested_fix: string;
  retry_recommended: boolean;
  confidence: "low" | "medium" | "high";
  latency_ms: number;
  model: string;
}

export type ChatEvent =
  | { type: "token"; text: string }
  | { type: "actions"; actions: ProposedAction[]; rejected: { raw: unknown; why: string }[]; error?: string }
  | {
      type: "done";
      interaction_id: string | null;
      latency_ms: number | null;
      load_ms: number | null;
      eval_count: number | null;
      context_bytes: number;
      unverified_numbers: string[];
      claims_action: boolean;
    }
  | { type: "error"; status?: string; message: string };

export const ai = {
  status: () => request<AIStatus>("/ai/status"),
  models: () => request<{ reachable: boolean; active_model: string; models: AIModel[] }>("/ai/models"),
  unload: (model: string) =>
    request<{ unloaded: string }>("/ai/models/unload", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model }),
    }),
  context: () => request<Record<string, unknown>>("/ai/context"),
  approve: (id: string) => request<ProposedAction>(`/ai/actions/${id}/approve`, { method: "POST" }),
  reject: (id: string) => request<ProposedAction>(`/ai/actions/${id}/reject`, { method: "POST" }),
  diagnose: (jobId: string) => request<Diagnosis>(`/ai/diagnose/jobs/${jobId}`, { method: "POST" }),
  draftWorkflow: (prompt: string, input_asset_id: string) =>
    request<WorkflowPlan>("/ai/workflows/draft", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ prompt, input_asset_id }),
    }),
  /** Stream the Copilot's answer (NDJSON over fetch). */
  async chat(question: string, history: { role: string; content: string }[], onEvent: (e: ChatEvent) => void, signal?: AbortSignal) {
    let res: Response;
    try {
      res = await fetch(`${V1}/ai/chat`, {
        method: "POST",
        credentials: "include",
        headers: { "Content-Type": "application/json", ...GUARD_HEADER },
        body: JSON.stringify({ question, history }),
        signal,
      });
    } catch {
      onEvent({ type: "error", message: `Cannot reach the RenderGrid API at ${API_URL}` });
      return;
    }
    if (!res.ok || !res.body) {
      signedOut(res.status);
      let detail = `Copilot request failed (${res.status})`;
      try {
        const body = await res.json();
        if (typeof body.detail === "string") detail = body.detail;
      } catch {
        /* non-JSON */
      }
      onEvent({ type: "error", message: detail });
      return;
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let nl: number;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (line) onEvent(JSON.parse(line) as ChatEvent);
      }
    }
  },
};

export const workflows = {
  validate: (workflow: WorkflowIn, input_asset_id: string, prompt?: string) =>
    request<WorkflowPlan>("/workflows/validate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workflow, input_asset_id, prompt }),
    }),
  run: (workflow: WorkflowIn, input_asset_id: string, origin: "ai" | "manual", prompt?: string) =>
    request<WorkflowRun>("/workflows", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ workflow, input_asset_id, origin, prompt }),
    }),
  list: () => request<{ id: string; name: string; origin: string; status: string; created_at: string; steps: number; steps_done: number }[]>("/workflows"),
  get: (id: string) => request<WorkflowRun>(`/workflows/${id}`),
  cancel: (id: string) => request<WorkflowRun>(`/workflows/${id}/cancel`, { method: "POST" }),
};

// ---- Phase 5A: hybrid cloud storage ------------------------------------------------------------

export interface StorageCheck {
  ok: boolean;
  value?: unknown;
  error?: string;
  ms: number;
}

export interface StorageStatus {
  mode: "local" | "s3";
  local_volume: { total_bytes: number; used_bytes: number; free_bytes: number };
  sync: { by_status: Record<string, { files: number; bytes: number }>; evicted_local_copies: number };
  provider: { provider: "local" | "s3"; bucket?: string; prefix?: string; region?: string; note?: string; error?: string; checks?: Record<string, StorageCheck> };
  usage?: { current_objects: number; current_bytes: number; noncurrent_versions: number; noncurrent_bytes: number; delete_markers: number };
  credentials?: { source: string; role: string };
}

export interface StorageAsset {
  id: string;
  kind: "upload" | "output";
  name: string;
  content_type: string;
  size_bytes: number;
  sha256: string;
  sync_status: "local_only" | "pending" | "syncing" | "synced" | "failed";
  sync_error: string | null;
  sync_attempts: number;
  object_key: string | null;
  object_version: string | null;
  object_checksum: string | null;
  synced_at: string | null;
  local_present: boolean;
  created_at: string;
}

export interface ObjectVersion {
  version_id: string;
  latest: boolean;
  size: number;
  modified: string;
  etag: string | null;
  delete_marker: boolean;
}

const post = <T,>(path: string) => request<T>(path, { method: "POST" });

export const cloud = {
  status: () => request<StorageStatus>("/storage/status"),
  diagnostics: () => request<{ checks: Record<string, StorageCheck>; cached?: boolean }>("/storage/diagnostics"),
  roundTrip: () =>
    post<{ ok: boolean; key: string; bytes: number; checksum_verified?: boolean; put_ms?: number; get_ms?: number; delete_ms?: number; error?: string }>(
      "/storage/diagnostics/round-trip",
    ),
  assets: () => request<StorageAsset[]>("/storage/assets"),
  evict: (id: string) => post<{ local_present: boolean }>(`/storage/assets/${id}/evict`),
  restoreLocal: (id: string) => post<{ local_present: boolean }>(`/storage/assets/${id}/restore-local`),
  resync: (id: string) => post<{ sync_status: string }>(`/storage/assets/${id}/resync`),
  versions: (id: string) => request<{ key: string; current_version: string | null; versions: ObjectVersion[] }>(`/storage/assets/${id}/versions`),
  restoreVersion: (id: string, vid: string) =>
    post<{ restored_from: string; new_version: string }>(`/storage/assets/${id}/versions/${encodeURIComponent(vid)}/restore`),
  link: (id: string) => request<{ source: "s3-presigned" | "api"; url: string; expires_at: string | null }>(`/media/${id}/link`),
};

// ---- Phase 5B: task dispatch (local vs Amazon SQS) ----------------------------------------------

export interface QueueStats {
  name: string;
  visible: number;
  in_flight: number;
  delayed: number;
  visibility_timeout_s: number;
  retention_s: number;
  long_poll_s: number;
  encrypted: boolean;
  max_receive_count: number | null;
}

export interface QueueStatus {
  mode: "local" | "sqs";
  semantics: { aspect: string; local: string; sqs: string }[];
  dispatched_not_claimed?: number;
  requests_per_day?: Record<string, Record<string, number>>;
  free_tier_note?: string;
  queues?: { tasks: QueueStats; dlq?: QueueStats };
  error?: string;
}

export interface DeadLetter {
  message_id: string;
  body: string;
  valid_task: boolean;
  receive_count: number;
  sent_at: string;
}

export const dispatchApi = {
  status: () => request<QueueStatus>("/queue/status"),
  dlq: () => request<{ messages: DeadLetter[] }>("/queue/dlq"),
  redrive: (id: string) => request<{ new_message_id: string }>(`/queue/dlq/${encodeURIComponent(id)}/redrive`, { method: "POST" }),
  remove: (id: string) => request<{ deleted: string }>(`/queue/dlq/${encodeURIComponent(id)}/delete`, { method: "POST" }),
  roundTrip: () => request<{ ok: boolean; send_ms?: number; receive_ms?: number; delete_ms?: number; error?: string; queue?: string }>("/queue/diagnostics/round-trip", { method: "POST" }),
  poison: () => request<{ message_id: string }>("/queue/test/poison", { method: "POST" }),
};

// ---- Phase 5: accounts, sessions, audit ------------------------------------------------------

export type Role = "viewer" | "operator" | "admin";
export const ROLES: Role[] = ["viewer", "operator", "admin"];
export const ROLE_NOTE: Record<Role, string> = {
  viewer: "reads everything, changes nothing",
  operator: "uploads, runs jobs and workflows, uses the Copilot; changes only their own work",
  admin: "everything, including worker policy, storage and queue administration, accounts and the audit log",
};

export interface User {
  id: string;
  username: string;
  role: Role;
  disabled: boolean;
  created_at: string;
  last_login_at: string | null;
  password_changed_at: string;
  session?: { id: string; expires_at: string };
}

export interface SessionRow {
  id: string;
  username: string;
  client: string;
  ip: string;
  created_at: string;
  last_seen_at: string;
  expires_at: string;
  current: boolean;
}

export type AuditOutcome = "ok" | "denied" | "failed" | "error" | "limited";

export interface AuditEventRow {
  id: number;
  ts: string;
  username: string;
  action: string;
  target: string;
  outcome: AuditOutcome;
  status_code: number | null;
  ip: string;
  detail: Record<string, unknown>;
}

const json = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

export const authApi = {
  status: () => request<{ users_exist: boolean; bootstrap: string }>("/auth/status"),
  me: () => request<User>("/auth/me"),
  login: (username: string, password: string) => request<User>("/auth/login", json({ username, password })),
  logout: () => request<{ signed_out: boolean }>("/auth/logout", { method: "POST" }),
  changePassword: (current_password: string, new_password: string) =>
    request<{ changed: boolean }>("/auth/password", json({ current_password, new_password })),
  mySessions: () => request<SessionRow[]>("/auth/sessions"),
  allSessions: () => request<SessionRow[]>("/auth/sessions/all"),
  revokeSession: (id: string) => request<{ revoked: boolean }>(`/auth/sessions/${id}/revoke`, { method: "POST" }),
  users: () => request<User[]>("/auth/users"),
  createUser: (username: string, password: string, role: Role) => request<User>("/auth/users", json({ username, password, role })),
  updateUser: (id: string, patch: { role?: Role; disabled?: boolean }) =>
    request<User>(`/auth/users/${id}`, { ...json(patch), method: "PUT" }),
  resetPassword: (id: string, new_password: string) => request<{ reset: boolean }>(`/auth/users/${id}/password`, json({ new_password })),
  audit: (q: { outcome?: AuditOutcome; username?: string; action?: string; limit?: number } = {}) => {
    const params = new URLSearchParams(Object.entries(q).filter(([, v]) => v !== undefined && v !== "").map(([k, v]) => [k, String(v)]));
    return request<{ events: AuditEventRow[]; today: Partial<Record<AuditOutcome, number>> }>(`/audit${params.size ? `?${params}` : ""}`);
  },
};

// ---- Phase 5: laboratory ------------------------------------------------------------------------

export interface BenchCell {
  strategy: Strategy;
  workers: number;
}

export interface BenchSummaryRow extends BenchCell {
  trials: number;
  wall_s_median: number;
  wall_s_min: number;
  wall_s_max: number;
  fps: number | null;
  speedup: number;
  baseline: boolean;
  output_bytes: number | null;
  workers_used: number | null;
}

export interface BenchTrial extends BenchCell {
  seq: number;
  repeat: number;
  status: "waiting" | "warming" | "running" | "completed" | "failed" | "cancelled";
  wall_s: number | null;
  queue_wait_s: number | null;
  frames: number | null;
  fps: number | null;
  output_bytes: number | null;
  workers_used: number | null;
  vm_cpu_avg: number | null;
  vm_mem_peak: number | null;
  job_id: string | null;
  started_at: string | null;
  finished_at: string | null;
  note: string;
}

export interface BenchRun {
  id: string;
  name: string;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
  input_asset_id: string | null;
  input_name: string;
  config: { params: CompressParams; segment_seconds: number; matrix: BenchCell[]; repeats: number };
  environment: Record<string, string | number | null>;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  trials_total: number;
  trials_done: number;
  current: { seq: number; strategy: Strategy; workers: number; status: string; note: string; job_id: string | null } | null;
  summary: BenchSummaryRow[];
  trials?: BenchTrial[];
}

export interface BenchIn {
  name: string;
  input_asset_id: string;
  params: CompressParams;
  segment_seconds: number;
  matrix: BenchCell[];
  repeats: number;
}

export type ChaosKind = "worker_kill" | "worker_pause";

export interface ChaosExperimentRow {
  id: string;
  kind: ChaosKind;
  status: "requested" | "injected" | "completed" | "failed" | "cancelled";
  job_id: string | null;
  target_container: string | null;
  target_worker: string | null;
  target_task: string | null;
  requested_at: string;
  injected_at: string | null;
  finished_at: string | null;
  error: string | null;
  result: {
    timeline?: { at: string; what: string }[];
    target_kind?: string | null;
    target_attempt?: number | null;
    detected_s?: number;
    detected_by?: string;
    tasks_released_s?: number;
    replacement_started_s?: number;
    task_restarted_s?: number;
    task_restarted_on?: string;
    task_attempts?: number;
    job_status?: string;
    job_finished_s?: number | null;
    frames_expected?: number | null;
    frames_output?: number | null;
    frames_ok?: boolean;
    dead_tasks?: number;
    verdict?: string;
  };
}

export const labApi = {
  benchmarks: () => request<BenchRun[]>("/benchmarks"),
  benchmark: (id: string) => request<BenchRun>(`/benchmarks/${id}`),
  startBenchmark: (body: BenchIn) => request<BenchRun>("/benchmarks", json(body)),
  cancelBenchmark: (id: string) => request<BenchRun>(`/benchmarks/${id}/cancel`, { method: "POST" }),
  exportUrl: (id: string, kind: "csv" | "html") => `${V1}/benchmarks/${id}/export.${kind}`,
  chaos: () => request<ChaosExperimentRow[]>("/chaos"),
  startChaos: (body: { kind: ChaosKind; confirm: boolean; input_asset_id?: string }) => request<ChaosExperimentRow>("/chaos", json(body)),
  cancelChaos: (id: string) => request<ChaosExperimentRow>(`/chaos/${id}/cancel`, { method: "POST" }),
};

// ---- Phase 5: settings, costs, reports ------------------------------------------------------------

export interface CostModel {
  currency: string;
  s3_per_gb_month: number | null;
  sqs_per_million: number | null;
  sqs_free_per_month: number | null;
  cloud_vcpu_hour: number | null;
  electricity_per_kwh: number | null;
  watts_per_busy_worker: number | null;
  source_note: string;
}

export interface CostLine {
  item: string;
  quantity: number | null;
  unit: string;
  price: number | null;
  price_unit: string;
  cost: number | null;
  basis: string;
}

export interface CostEstimate {
  hypothetical: true;
  currency: string;
  model: CostModel;
  usage: {
    window_days: number;
    busy_worker_seconds: number;
    tasks: number;
    jobs_completed: number;
    s3_stored_bytes: number;
    sqs_requests: number;
    sqs_days_counted: number;
    worker_cpus: number;
    storage_mode: string;
    queue_mode: string;
  };
  lines: CostLine[];
  monthly_total: number | null;
  priced_lines: number;
  note: string;
}

export type RuntimeSettings = Record<string, unknown> & { version: string; where_to_change: string };

export interface ActivityReport {
  period: { days: number; from: string; to: string };
  generated: { app_version: string; storage_mode: string; queue_mode: string };
  jobs: {
    created: number;
    by_status: Record<string, number>;
    by_type: Record<string, number>;
    compress_by_strategy: { strategy: string; jobs: number; median_wall_s: number | null; p90_wall_s: number | null }[];
    bytes_in: number;
    bytes_out: number;
    compressed_jobs: number;
    median_reduction: number | null;
  };
  reliability: Record<string, number>;
  cluster: Record<string, number | null>;
  ai: { kind: string; status: string; calls: number; median_ms: number | null }[];
  storage: { by_sync_status: Record<string, number> };
  security: { by_outcome: Record<string, number>; logins: Record<string, number> };
  benchmarks: { name: string; id: string; finished_at: string | null; summary: BenchSummaryRow[] }[];
  chaos: { kind: string; status: string; verdict: string | null; detected_s: number | null; task_restarted_s: number | null; job_finished_s: number | null; frames_ok: boolean | null; at: string }[];
  costs: CostEstimate;
}

export const governance = {
  costModel: () => request<CostModel>("/settings/cost-model"),
  saveCostModel: (m: CostModel) => request<CostModel>("/settings/cost-model", { ...json(m), method: "PUT" }),
  runtime: () => request<RuntimeSettings>("/settings/runtime"),
  costs: (days: 1 | 7 | 30) => request<CostEstimate>(`/costs?days=${days}`),
  report: (days: 1 | 7 | 30) => request<ActivityReport>(`/reports/summary?days=${days}`),
  reportUrl: (days: 1 | 7 | 30) => `${V1}/reports/export.html?days=${days}`,
};

// ---- Phase 6: speech --------------------------------------------------------------------------

export const SPEECH_LANGUAGES = ["auto", "en", "hi", "te", "ta", "kn", "ml", "mr", "bn", "gu", "ur", "es", "fr", "de", "ja", "zh", "ar"] as const;
export type SpeechLanguage = (typeof SPEECH_LANGUAGES)[number];

export interface SpeechStatus {
  model: string;
  installed: boolean;
  languages: string | null;
  revision: string | null;
  size_bytes: number | null;
  fetched_at: string | null;
  beam_size: number;
  max_minutes: number;
  install_hint: string | null;
}

export interface TranscriptSegment {
  start: number;
  end: number;
  text: string;
}

export interface TranscriptRow {
  id: string;
  job_id: string | null;
  asset_id: string;
  source?: string;
  language: string;
  language_probability: number;
  requested_language: string;
  duration_s: number;
  model: string;
  word_count: number;
  segment_count: number;
  processing_s: number;
  realtime_factor: number | null;
  quality: {
    mean_logprob?: number | null;
    dropped_segments?: number;
    low_confidence?: boolean;
    language_supported_well?: boolean;
    translated_from?: string;
    source_language?: string;
    note?: string;
  };
  created_at: string;
  preview: string;
  segments?: TranscriptSegment[];
}

export interface TranscriptAnswer {
  found: boolean;
  answer: string;
  citations: { at: string; quote: string; seconds?: number; verified: boolean; reason: string | null }[];
  verified_citations?: number;
  partial_context: boolean;
  segments_sent?: number;
  segments_total?: number;
  latency_ms?: number;
  model?: string;
}

export interface TranscriptSummary {
  summary: string;
  topics: string[];
  chapters: { at: string; seconds: number; title: string }[];
  dropped_chapters?: { at: string; title: string; reason: string }[];
  partial_context: boolean;
  latency_ms?: number;
  model?: string;
}

export const speechApi = {
  status: () => request<SpeechStatus>("/speech/status"),
  transcripts: (q: { asset_id?: string; job_id?: string } = {}) => {
    const params = new URLSearchParams(Object.entries(q).filter(([, v]) => v) as [string, string][]);
    return request<TranscriptRow[]>(`/transcripts${params.size ? `?${params}` : ""}`);
  },
  transcript: (id: string) => request<TranscriptRow>(`/transcripts/${id}`),
  downloadUrl: (id: string, format: "srt" | "vtt" | "txt" | "json") => `${V1}/transcripts/${id}/download?format=${format}`,
  ask: (id: string, question: string) => request<TranscriptAnswer>(`/ai/transcripts/${id}/ask`, json({ question })),
  summary: (id: string) => request<TranscriptSummary>(`/ai/transcripts/${id}/summary`, { method: "POST" }),
};

// ---- Phase 8: media operations, batches, analyses, prediction, anomalies, search, AWS ---------------

export interface Prediction {
  seconds: number | null;
  low?: number;
  high?: number;
  samples: number;
  basis: string;
  loo_mae_s?: number | null;
  model?: string;
}

export interface BatchRow {
  id: string;
  name: string;
  type: JobType;
  params: Record<string, unknown>;
  created_at: string;
  jobs_total: number;
  jobs_done: number;
  status_counts: Record<string, number>;
  rejected: { asset_id: string; file?: string; reason: string }[];
  status: string;
  jobs?: { id: string; status: JobStatus; input: string; output_asset_id: string | null; error: string | null }[];
}

export interface AnalysisRow {
  id: string;
  job_id: string | null;
  asset_id: string;
  kind: "quality" | "scenes" | "highlights";
  result: Record<string, unknown>;
  created_at: string;
}

export interface AnomalyRow {
  id: number;
  kind: string;
  severity: "info" | "warning" | "critical";
  subject: string;
  message: string;
  data: Record<string, unknown>;
  opened_at: string;
  closed_at: string | null;
}

export interface SearchHit {
  transcript_id: string;
  asset_id: string;
  source: string;
  language: string;
  start: number;
  end: number;
  text: string;
  lexical_score: number;
  ai_relevant?: boolean;
}

export interface SearchResult {
  query: string;
  stages: string[];
  results: SearchHit[];
  passages_searched: number;
  expansion: { terms: string[]; paraphrase: string } | null;
  judged_relevant: number | null;
  ai_error: string | null;
  method: string;
}

export const opsApi = {
  predict: (body: { type: JobType; input_asset_id: string; params: Record<string, unknown>; strategy?: Strategy }) =>
    request<Prediction>("/jobs/predict", json(body)),
  accuracy: () =>
    request<{ jobs: number; mae_s?: number; median_abs_pct_error?: number | null; within_25pct?: number; worst_s?: number;
      forecast: { arrivals_10min: number; median_task_s: number | null; workers: number } }>("/predictions/accuracy"),
  anomalies: (openOnly = false) => request<AnomalyRow[]>(`/anomalies${openOnly ? "?open_only=true" : ""}`),
  batches: () => request<BatchRow[]>("/batches"),
  batch: (id: string) => request<BatchRow>(`/batches/${id}`),
  createBatch: (body: { name: string; type: JobType; params: Record<string, unknown>; asset_ids: string[] }) =>
    request<BatchRow>("/batches", json(body)),
  cancelBatch: (id: string) => request<BatchRow>(`/batches/${id}/cancel`, { method: "POST" }),
  analyses: (q: { asset_id?: string; kind?: string; job_id?: string } = {}) => {
    const p = new URLSearchParams(Object.entries(q).filter(([, v]) => v) as [string, string][]);
    return request<AnalysisRow[]>(`/analyses${p.size ? `?${p}` : ""}`);
  },
  hlsUrl: (assetId: string) => `${V1}/media/${assetId}/hls/master.m3u8`,
  search: (q: string, ai = true) => request<SearchResult>(`/search?q=${encodeURIComponent(q)}&ai=${ai}`),
  translate: (transcriptId: string, target: string) => request<TranscriptRow>(`/ai/transcripts/${transcriptId}/translate`, json({ target })),
  cloud: (refresh = false) => request<Record<string, any>>(`/cloud/monitoring${refresh ? "?refresh=true" : ""}`), // eslint-disable-line @typescript-eslint/no-explicit-any
};
