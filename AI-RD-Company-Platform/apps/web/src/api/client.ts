// 业务 API 客户端。
//
// 03b「双渲染栈集成契约」：所有面板数据来自业务 API，不从地图投影反推业务详情。
// 因此本模块是 React 面板唯一的数据入口，地图投影不参与业务查询。

import type { AgentDirectoryEntry } from "../visual/projection";
import type { ServerEvent } from "../visual/projection";

export const API_BASE = "/api/v1";
export const ACTOR_HEADER = "X-Actor-Id";

export class ApiError extends Error {
  constructor(
    readonly code: string,
    message: string,
    readonly details: Record<string, unknown> = {},
  ) {
    super(message);
  }
}

let actorId = "user:ceo";

/** 设置当前主体标识。所有请求都带 X-Actor-Id。 */
export function setActorId(value: string): void {
  actorId = value;
}

export function getActorId(): string {
  return actorId;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      [ACTOR_HEADER]: actorId,
      ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    let code = "HTTP_ERROR";
    let message = `请求失败：${res.status}`;
    let details: Record<string, unknown> = {};
    try {
      const body = (await res.json()) as {
        code?: string;
        message?: string;
        details?: Record<string, unknown>;
      };
      code = body.code ?? code;
      message = body.message ?? message;
      details = body.details ?? {};
    } catch {
      /* 响应体不是 JSON，保留默认信息 */
    }
    throw new ApiError(code, message, details);
  }
  return (await res.json()) as T;
}

export function getJson<T>(path: string): Promise<T> {
  return request<T>(path);
}

export function postJson<T>(path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method: "POST",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

// ---------- 快照与事件 ----------

export interface SnapshotTask {
  task_id: string;
  key: string;
  title: string;
  status: string;
  owner_id: string | null;
  revision: number;
}

export interface Snapshot {
  project_id: string;
  status: string;
  revision: number;
  tasks: SnapshotTask[];
  blockers: Array<{ task_id: string; reason: string }>;
  budget: { amount: number; used: number };
  event_cursor: string;
  server_time: string;
}

export function fetchSnapshot(projectId: string): Promise<Snapshot> {
  return getJson<Snapshot>(
    `/projects/${encodeURIComponent(projectId)}/snapshot`,
  );
}

/** SSE 订阅地址。EventSource 不能自定义请求头，故 actor 走查询参数由服务端解析；
 *  主体仍以 URL 传入，前端不缓存凭据。 */
export function eventsUrl(projectId: string, sinceSeq: number): string {
  return (
    `${API_BASE}/projects/${encodeURIComponent(projectId)}/events` +
    `?since_seq=${sinceSeq}`
  );
}

// ---------- 任务 ----------

export interface TaskSummary {
  task_id: string;
  key: string;
  title: string;
  status: string;
  owner_id: string | null;
  priority: number;
  blocked_reason?: string | null;
  criterion_ids?: string[];
}

export function fetchTasks(projectId: string): Promise<{ items: TaskSummary[] }> {
  return getJson<{ items: TaskSummary[] }>(
    `/projects/${encodeURIComponent(projectId)}/tasks`,
  );
}

export interface TaskDetail {
  task_id: string;
  project_id: string;
  key: string;
  title: string;
  status: string;
  owner_id: string | null;
  priority: number;
  inputs: unknown[];
  outputs: unknown[];
  depends_on: string[];
  criterion_ids: string[];
  required_capabilities: string[];
  review_only: boolean;
  blocked_reason: string | null;
  revision: number;
}

export function fetchTask(taskId: string): Promise<TaskDetail> {
  return getJson<TaskDetail>(`/tasks/${encodeURIComponent(taskId)}`);
}

// ---------- 运行与证据 ----------

export interface RunSummary {
  run_id: string;
  attempt: number;
  tool_version: string;
  exit_code: number | null;
  started_at: string | null;
  ended_at: string | null;
  status: string;
}

export function fetchTaskRuns(
  taskId: string,
): Promise<{ items: RunSummary[] }> {
  return getJson<{ items: RunSummary[] }>(
    `/tasks/${encodeURIComponent(taskId)}/runs`,
  );
}

export interface RunDetail {
  run_id: string;
  task_id: string;
  attempt: number;
  tool_id: string;
  tool_version: string;
  status: string;
  exit_code: number | null;
  input_digests: string[];
  output_refs: string[];
  validation_results: Array<Record<string, unknown>>;
  repro_binding: Record<string, unknown> | null;
  failure_reason: string | null;
  retryable: boolean | null;
  started_at: string | null;
  ended_at: string | null;
}

export function fetchRun(runId: string): Promise<RunDetail> {
  return getJson<RunDetail>(`/runs/${encodeURIComponent(runId)}`);
}

export interface EvidenceItem {
  evidence_id: string;
  kind: string;
  digest: string;
  source_ref: string;
  registered_at: string;
}

export function fetchRunEvidence(
  runId: string,
): Promise<{ items: EvidenceItem[]; partial: EvidenceItem[] }> {
  return getJson<{ items: EvidenceItem[]; partial: EvidenceItem[] }>(
    `/runs/${encodeURIComponent(runId)}/evidence`,
  );
}

// ---------- 时间线 ----------

export interface TimelineItem {
  occurred_at: string;
  entity_type: string;
  entity_id: string;
  summary: string;
  actor_id: string;
  ref: { event_id: string; seq: number; type: string };
}

export function fetchTimeline(
  projectId: string,
): Promise<{ items: TimelineItem[] }> {
  return getJson<{ items: TimelineItem[] }>(
    `/projects/${encodeURIComponent(projectId)}/timeline`,
  );
}

// ---------- 实验室能力 ----------

export interface LabCapability {
  lab_id: string;
  discipline_code: string;
  capability: string;
  availability: string;
  gap_reason: string;
  tool_ids: string[];
}

export function fetchLabs(): Promise<{ items: LabCapability[] }> {
  return getJson<{ items: LabCapability[] }>("/labs");
}

// ---------- 岗位目录 ----------

/** 岗位目录。显示名与岗位色以服务端登记为准，此处为无服务端时的静态回退。 */
export const FALLBACK_DIRECTORY: AgentDirectoryEntry[] = [
  { agent_id: "user:ceo", display_name: "CEO", role_key: "ceo_proxy" },
  { agent_id: "agent:pm", display_name: "项目经理", role_key: "pm" },
  { agent_id: "agent:comm", display_name: "通信工程师", role_key: "researcher" },
  { agent_id: "agent:reviewer", display_name: "独立复核人", role_key: "reviewer" },
  { agent_id: "auditor:trace", display_name: "追溯审计员", role_key: "quality" },
  { agent_id: "service:scheduler", display_name: "调度服务", role_key: "tool_platform" },
];

export function directoryFrom(
  entries: AgentDirectoryEntry[],
): Map<string, AgentDirectoryEntry> {
  return new Map(entries.map((e) => [e.agent_id, e]));
}

export type { ServerEvent };
