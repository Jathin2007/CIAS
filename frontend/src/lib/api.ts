export const API_URL = (process.env.NEXT_PUBLIC_API_URL || "http://localhost:8100").replace(/\/$/, "");
const V1 = `${API_URL}/api/v1`;

export type JobStatus = "queued" | "running" | "completed" | "failed" | "cancelled";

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

export interface Job {
  id: string;
  type: string;
  status: JobStatus;
  params: CompressParams;
  progress: number;
  attempts: number;
  max_attempts: number;
  cancel_requested: boolean;
  worker_id: string | null;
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
}

export interface WorkerInfo {
  id: string;
  hostname: string;
  state: "idle" | "busy" | "stopping";
  current_job: string;
  jobs_completed: string;
  jobs_failed: string;
  ffmpeg_threads: string;
  started_at: string;
  last_seen: string;
  ttl_s: number;
}

export interface Overview {
  jobs: Record<JobStatus, number>;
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
  container_metrics: { available: boolean; reason: string };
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
  createJob: (input_asset_id: string, params: CompressParams) =>
    request<Job>("/jobs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type: "compress", input_asset_id, params }),
    }),
  cancelJob: (id: string) => request<Job>(`/jobs/${id}/cancel`, { method: "POST" }),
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
