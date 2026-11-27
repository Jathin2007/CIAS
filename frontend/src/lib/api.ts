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
  type: string;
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
  ai: { reachable: boolean; latency_ms?: number; model: string; model_installed?: boolean; error?: string };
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

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${V1}${path}`, { cache: "no-store", ...init });
  } catch {
    throw new ApiError(0, `Cannot reach the RenderGrid API at ${API_URL}`);
  }
  if (!res.ok) {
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
    xhr.upload.onprogress = (e) => e.lengthComputable && onProgress(e.loaded / e.total);
    xhr.onload = () => {
      let body: { detail?: string } & Partial<Media> = {};
      try {
        body = JSON.parse(xhr.responseText);
      } catch {
        /* ignore */
      }
      if (xhr.status === 201) resolve(body as Media);
      else reject(new ApiError(xhr.status, body.detail || `Upload failed (${xhr.status})`));
    };
    xhr.onerror = () => reject(new ApiError(0, `Cannot reach the RenderGrid API at ${API_URL}`));
    const form = new FormData();
    form.append("file", file);
    xhr.send(form);
  });
}
