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

// ---------- 项目列表 ----------

export interface ProjectSummary {
  project_id: string;
  name: string;
  status: string;
  budget_used: number;
  task_count: number;
}

/** 项目列表。像素总部默认展示第一个业务项目。 */
export function fetchProjects(): Promise<{ items: ProjectSummary[] }> {
  return getJson<{ items: ProjectSummary[] }>("/projects");
}

/**
 * 解析要展示的项目标识。
 *
 * 优先用调用方指定的项目；未指定时取项目列表的第一项。列表为空说明
 * 尚未建过项目，调用方据此提示而不是去猜一个不存在的标识。
 */
export async function resolveProjectId(preferred?: string): Promise<string | null> {
  if (preferred) return preferred;
  const list = await fetchProjects();
  return list.items[0]?.project_id ?? null;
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
  entity_id: string | null;
  summary: string;
  actor_id: string;
  ref: { event_id: string; seq: number; type: string };
  /** 事件类型 —— 派生清单时按它推进状态。 */
  type: string;
  /** 事件载荷 —— 派生清单时按它取业务字段。 */
  payload?: Record<string, unknown>;
}

export function fetchTimeline(
  projectId: string,
): Promise<{ items: TimelineItem[] }> {
  return getJson<{ items: TimelineItem[] }>(
    `/projects/${encodeURIComponent(projectId)}/timeline`,
  );
}

/** 按实体类型读取时间线条目。 */
async function fetchTimelineEvents(
  projectId: string,
  entityType: string,
): Promise<TimelineItem[]> {
  const res = await getJson<{ items: TimelineItem[] }>(
    `/projects/${encodeURIComponent(projectId)}/timeline` +
      `?entity_type=${encodeURIComponent(entityType)}`,
  );
  return res.items ?? [];
}

function stringFrom(
  payload: Record<string, unknown> | undefined,
  key: string,
): string | null {
  const v = payload?.[key];
  return typeof v === "string" && v ? v : null;
}

function numberFrom(
  payload: Record<string, unknown> | undefined,
  key: string,
): number | null {
  const v = payload?.[key];
  return typeof v === "number" ? v : null;
}

/** 会议首个议程主题即会议标题。 */
function meetingTopic(e: TimelineItem): string | null {
  const agenda = e.payload?.agenda;
  if (!Array.isArray(agenda)) return null;
  for (const a of agenda) {
    if (a && typeof a === "object" && typeof (a as { topic?: unknown }).topic === "string") {
      return (a as { topic: string }).topic;
    }
  }
  return null;
}

/** 会议事件 → 会议状态。取消是终态，其余按最后一条事件推进。 */
function meetingStatus(eventType: string, current: string): string {
  if (eventType === "meeting.cancelled") return "cancelled";
  if (eventType === "meeting.round_completed") return "running";
  if (eventType === "meeting.started") return current === "scheduled" ? "scheduled" : current;
  return current;
}

/** 交付事件 → 交付状态。 */
function releaseStatus(eventType: string, current: string): string {
  switch (eventType) {
    case "release.candidate_created":
      return "frozen";
    case "release.ready":
      return "release.ready";
    case "release.signed_off":
      return "signed";
    case "release.rejected":
      return "draft";
    default:
      return current;
  }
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

// ---------- 会议 ----------

export interface MeetingSummary {
  meeting_id: string;
  title: string;
  status: string;
  round_no: number;
  occurred_at: string;
}

/**
 * 项目会议清单。
 *
 * 契约里没有按项目列会议的端点，会议与交付都从已登记的时间线派生：
 * 时间线按实体类型给出会议与交付的事件流，据此还原每场会议与每个交付
 * 包的当前状态。前端不另造接口。
 */
export async function fetchMeetings(
  projectId: string,
): Promise<{ items: MeetingSummary[] }> {
  const events = await fetchTimelineEvents(projectId, "meeting");
  const byId = new Map<string, MeetingSummary>();
  for (const e of events) {
    const id = e.entity_id;
    if (!id) continue;
    const cur = byId.get(id);
    const next: MeetingSummary = cur ?? {
      meeting_id: id,
      title: meetingTopic(e) ?? "",
      status: "scheduled",
      round_no: 0,
      occurred_at: e.occurred_at,
    };
    next.status = meetingStatus(e.type, cur?.status ?? "scheduled");
    if (e.type === "meeting.round_completed") {
      const idx = numberFrom(e.payload, "round_index");
      if (idx !== null) next.round_no = idx;
    }
    next.occurred_at = e.occurred_at;
    byId.set(id, next);
  }
  return { items: [...byId.values()] };
}

/** 会议详情（按标识读取，用于查看议程与轮次）。 */
export interface MeetingDetail {
  meeting_id: string;
  agenda: Array<{ topic?: string; related_task_ids?: string[] }>;
  participants: string[];
  status: string;
  rounds: Array<{ round_index: number; statements: unknown[] }>;
}

export function fetchMeeting(meetingId: string): Promise<MeetingDetail> {
  return getJson<MeetingDetail>(`/meetings/${encodeURIComponent(meetingId)}`);
}

// ---------- 交付 ----------

export interface DeliverySummary {
  release_id: string;
  version: string;
  status: string;
  occurred_at: string;
}

/** 项目交付清单。同样从时间线派生，理由同 fetchMeetings。 */
export async function fetchReleases(
  projectId: string,
): Promise<{ items: DeliverySummary[] }> {
  const events = await fetchTimelineEvents(projectId, "release");
  const byId = new Map<string, DeliverySummary>();
  for (const e of events) {
    const id = e.entity_id;
    if (!id) continue;
    const cur = byId.get(id);
    const next: DeliverySummary = cur ?? {
      release_id: id,
      version: "",
      status: "draft",
      occurred_at: e.occurred_at,
    };
    if (e.type === "release.candidate_created") {
      const rv = stringFrom(e.payload, "requirement_version_id");
      if (rv) next.version = rv;
    }
    next.status = releaseStatus(e.type, cur?.status ?? "draft");
    next.occurred_at = e.occurred_at;
    byId.set(id, next);
  }
  return { items: [...byId.values()] };
}

/** 交付详情（按标识读取）。 */
export interface ReleaseDetail {
  release_id: string;
  status: string;
  requirement_version: string;
  items: Array<{ artifact_version_id: string; role: string; sha256: string }>;
  zip_sha256: string;
  signoff: { decision: string; reason: string } | null;
}

export function fetchRelease(releaseId: string): Promise<ReleaseDetail> {
  return getJson<ReleaseDetail>(`/releases/${encodeURIComponent(releaseId)}`);
}

// ---------- 项目元信息 ----------

export interface ProjectDetail {
  project_id: string;
  name: string;
  status: string;
  description?: string;
  budget?: { amount: number; used: number };
}

export function fetchProject(projectId: string): Promise<ProjectDetail> {
  return getJson<ProjectDetail>(`/projects/${encodeURIComponent(projectId)}`);
}

// ---------- CEO 指令与澄清 ----------

/** CEO 指令条目。 */
export interface DirectionSummary {
  direction_id: string;
  status: string;
  instruction_digest: string;
  target_os: string;
  created_at: string;
}

export function fetchDirections(
  projectId: string,
): Promise<{ items: DirectionSummary[] }> {
  return getJson<{ items: DirectionSummary[] }>(
    `/projects/${encodeURIComponent(projectId)}/directions`,
  );
}

/** 提交指令。正文交由服务端落对象存储，前端不留存。 */
export interface SubmitDirectionInput {
  instruction: string;
  target_os: string;
  delivery_format: string[];
  budget?: { amount: number };
  deadline?: string | null;
}

export function submitDirection(
  projectId: string,
  input: SubmitDirectionInput,
): Promise<{
  direction_id: string;
  status: string;
  clarification_count: number;
}> {
  return postJson(
    `/projects/${encodeURIComponent(projectId)}/directions`,
    input,
  );
}

/** 待澄清问题。 */
export interface ClarificationItem {
  question_id: string;
  dimension: string;
  question: string;
  blocking: boolean;
  answer: string | null;
  answered_by: string | null;
  answered_at: string | null;
}

export function fetchClarifications(
  directionId: string,
): Promise<{ items: ClarificationItem[]; pending_count: number }> {
  return getJson<{ items: ClarificationItem[]; pending_count: number }>(
    `/directions/${encodeURIComponent(directionId)}/clarifications`,
  );
}

/** CEO 答复澄清问题。 */
export function answerClarification(
  directionId: string,
  questionId: string,
  answer: string,
): Promise<{
  question_id: string;
  pending_count: number;
  direction_status: string;
}> {
  return postJson(
    `/directions/${encodeURIComponent(directionId)}` +
      `/clarifications/${encodeURIComponent(questionId)}/answer`,
    { answer },
  );
}

// ---------- 岗位目录 ----------

/** 服务端名册条目。 */
export interface RosterEntry {
  agent_id: string;
  display_name: string;
  actor_type: string;
  role: string;
  department: string;
  status: string;
}

/**
 * 岗位角色标识 → 界面岗位色键。
 *
 * 服务端登记的是细粒度角色（role_ai、role_hardware…），界面只有七种岗位色
 * （03b「岗位识别」）。这里把细粒度角色归到岗位色，未登记的角色按主管色
 * 兜底，不吞掉信息 —— 显示名仍取服务端登记值。
 */
const ROLE_KEY_BY_ROLE: Record<string, string> = {
  role_ceo: "ceo_proxy",
  role_pm: "pm",
  role_planner: "pm",
  role_analyst: "supervisor",
  role_comm: "researcher",
  role_physicist: "researcher",
  role_chemist: "researcher",
  role_ai: "engineer",
  role_hardware: "engineer",
  role_exec: "engineer",
  role_reviewer: "reviewer",
  role_auditor: "quality",
  role_service: "tool_platform",
  role_archivist: "tool_platform",
};

/** 读取服务端名册。名册是全公司人员，不是仅在办任务的人。 */
export function fetchRoster(): Promise<{ items: RosterEntry[] }> {
  return getJson<{ items: RosterEntry[] }>("/agents");
}

/** 岗位目录。显示名与岗位色以服务端登记为准，此处为无服务端时的静态回退。 */
export const FALLBACK_DIRECTORY: AgentDirectoryEntry[] = [
  { agent_id: "user:ceo", display_name: "CEO", role_key: "ceo_proxy", department: "总经办" },
  { agent_id: "agent:pm", display_name: "项目经理", role_key: "pm", department: "项目管理部" },
  { agent_id: "agent:comm", display_name: "通信工程师", role_key: "researcher", department: "信息通信与 AI 研究院" },
  { agent_id: "agent:reviewer", display_name: "独立复核人", role_key: "reviewer", department: "质量验证与交付部" },
  { agent_id: "auditor:trace", display_name: "追溯审计员", role_key: "quality", department: "质量验证与交付部" },
  { agent_id: "service:scheduler", display_name: "调度服务", role_key: "tool_platform", department: "科研工具与平台部" },
];

export function directoryFrom(
  entries: AgentDirectoryEntry[],
): Map<string, AgentDirectoryEntry> {
  return new Map(entries.map((e) => [e.agent_id, e]));
}

/** 部门标识 → 中文部门名。服务端名册登记的是标识，此处补显示名。 */
export const DEPARTMENT_NAMES: Record<string, string> = {
  dept_hq: "总经办",
  dept_pm: "项目管理部",
  dept_comm: "信息通信与 AI 研究院",
  dept_qa: "质量验证与交付部",
  dept_tool: "科研工具与平台部",
  dept_chip: "电子与芯片研究院",
  dept_ai: "算法与模型研究院",
  dept_phys: "物理与计算科学研究院",
  dept_chem: "化学与医药研究院",
  dept_doc: "知识与文档部",
};

/** 服务端名册 → 岗位目录。未登记岗位色时按主管色兜底。 */
export function directoryFromRoster(
  items: RosterEntry[],
): Map<string, AgentDirectoryEntry> {
  const map = new Map<string, AgentDirectoryEntry>();
  for (const e of items) {
    map.set(e.agent_id, {
      agent_id: e.agent_id,
      display_name: e.display_name,
      role_key: ROLE_KEY_BY_ROLE[e.role] ?? "supervisor",
      department: DEPARTMENT_NAMES[e.department] ?? e.department,
    });
  }
  return map;
}

export type { ServerEvent };
