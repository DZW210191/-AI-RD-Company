// 地图投影层：把服务端快照与事件流投影成显示模型。
//
// 03b「双渲染栈集成契约」的硬规则：
//   Event Store → Map Projection → Pixi Scene
// 投影层是唯一允许做状态推断的地方；PixiJS 只读投影结果。
//
// A07 的两条验收要求都落在这里：
//   「页面能从状态跳到原始任务」—— agent 投影必须带 task_id。
//   「断线重连后与快照一致」—— 投影是纯函数，重放同一事件序列必得同一结果。

import type { AgentProjection, LabSlot, RoomProjection, SceneProjection } from "./types";
import type { AgentState } from "./palette";

/** 服务端快照 —— GET /v1/projects/{id}/snapshot。 */
export interface ProjectSnapshot {
  project_id: string;
  status: string;
  revision: number;
  tasks: Array<{
    task_id: string;
    key: string;
    title: string;
    status: string;
    owner_id: string | null;
    revision: number;
  }>;
  blockers: Array<{ task_id: string; reason: string }>;
  budget: { amount: number; used: number };
  event_cursor: string;
  server_time: string;
}

/** 服务端事件 —— SSE 推送的数据帧。 */
export interface ServerEvent {
  event_id: string;
  seq: number;
  type: string;
  actor_id: string;
  payload: Record<string, unknown>;
  created_at: string;
}

/** 岗位与显示名的来源。服务端名册条目。 */
export interface AgentDirectoryEntry {
  agent_id: string;
  display_name: string;
  role_key: string;
  /** 部门标识 —— 来自服务端名册登记。 */
  department?: string;
}

const ROLE_KEY_BY_AGENT: Record<string, string> = {
  "user:ceo": "ceo_proxy",
  "agent:pm": "pm",
  "agent:planner": "pm",
  "agent:analyst": "supervisor",
  "agent:comm": "researcher",
  "agent:phys_sim": "researcher",
  "agent:chem_info": "researcher",
  "agent:ai_ml": "engineer",
  "agent:ai_eval": "engineer",
  "agent:chip_hw": "engineer",
  "agent:chip_sde": "engineer",
  "agent:qa_test": "engineer",
  "agent:qa_release": "engineer",
  "agent:reviewer": "reviewer",
  "auditor:trace": "quality",
  "agent:archivist": "tool_platform",
  "agent:plat_dev": "tool_platform",
  "service:scheduler": "tool_platform",
  "service:delivery": "tool_platform",
};

/** 任务状态 → 角色显示状态。 */
const TASK_STATE: Record<string, AgentState> = {
  draft: "idle",
  blocked: "blocked",
  ready: "idle",
  queued: "queued",
  running: "running",
  submitted: "review",
  rework: "rework",
  accepted: "idle",
};

/** 事件类型 → 角色显示状态的增量修正。 */
const EVENT_STATE: Record<string, AgentState> = {
  "task.transitioned": "queued",
  "task.blocked": "blocked",
  "task.review_requested": "review",
  "task.review_failed": "rework",
  "task.accepted": "idle",
  "run.started": "running",
  "run.completed": "review",
  "run.failed": "blocked",
  "run.timeout": "blocked",
  "run.cancelled": "idle",
  "scheduler.task_dispatched": "queued",
  "scheduler.agent_overloaded": "queued",
};

/**
 * 内部状态 —— 投影的输入。
 * 快照建基线，事件做增量。
 */
export interface ProjectionState {
  /** agent_id → 该 agent 名下的任务。 */
  tasksByOwner: Map<string, SnapshotTask[]>;
  /** agent_id → 当前显示状态。 */
  states: Map<string, AgentState>;
  /** task_id → 事件带来的并行计数。 */
  parallel: Map<string, number>;
  /** 已处理的最大 seq，用于去重与顺序冲突处理。 */
  lastSeq: number;
}

export interface SnapshotTask {
  task_id: string;
  key: string;
  title: string;
  status: string;
  owner_id: string | null;
  revision: number;
}

/** 由快照建立投影基线。 */
export function initState(snapshot: ProjectSnapshot): ProjectionState {
  const tasksByOwner = new Map<string, SnapshotTask[]>();
  const states = new Map<string, AgentState>();
  const parallel = new Map<string, number>();

  for (const t of snapshot.tasks) {
    const owner = t.owner_id;
    if (owner) {
      const list = tasksByOwner.get(owner) ?? [];
      list.push(t);
      tasksByOwner.set(owner, list);
    }
  }
  for (const [, tasks] of tasksByOwner) {
    const owner = tasks[0]!.owner_id!;
    states.set(owner, deriveState(tasks));
  }
  return { tasksByOwner, states, parallel, lastSeq: 0 };
}

function deriveState(tasks: SnapshotTask[]): AgentState {
  // 优先级：阻塞 > 返工 > 运行 > 待复核 > 排队 > 空闲
  const order: AgentState[] = ["blocked", "rework", "running", "review", "queued"];
  for (const s of order) {
    if (tasks.some((t) => TASK_STATE[t.status] === s)) return s;
  }
  return "idle";
}

/**
 * 应用一个事件。返回 false 表示该事件被丢弃。
 *
 * 丢弃规则（03「实时方案与性能」章）：
 *   - 重复事件：seq 不大于 lastSeq 即跳过。
 *   - 顺序冲突：较新版本应用，较旧版本跳过。
 */
export function applyEvent(state: ProjectionState, ev: ServerEvent): boolean {
  if (ev.seq <= state.lastSeq) return false;
  state.lastSeq = ev.seq;

  switch (ev.type) {
    case "task.created": {
      const p = ev.payload as {
        task_id: string;
        owner_id: string | null;
      };
      if (!p.owner_id) break;
      const list = state.tasksByOwner.get(p.owner_id) ?? [];
      list.push({
        task_id: p.task_id,
        key: p.task_id,
        title: "",
        status: "draft",
        owner_id: p.owner_id,
        revision: 1,
      });
      state.tasksByOwner.set(p.owner_id, list);
      break;
    }
    case "task.assigned": {
      const p = ev.payload as {
        task_id: string;
        from_owner: string | null;
        to_owner: string | null;
      };
      if (p.from_owner) {
        const list = (state.tasksByOwner.get(p.from_owner) ?? []).filter(
          (t) => t.task_id !== p.task_id,
        );
        state.tasksByOwner.set(p.from_owner, list);
      }
      if (p.to_owner) {
        const list = state.tasksByOwner.get(p.to_owner) ?? [];
        list.push({
          task_id: p.task_id,
          key: p.task_id,
          title: "",
          status: "ready",
          owner_id: p.to_owner,
          revision: 1,
        });
        state.tasksByOwner.set(p.to_owner, list);
      }
      break;
    }
    case "task.transitioned":
    case "task.blocked":
    case "task.review_requested":
    case "task.review_failed":
    case "task.accepted": {
      const p = ev.payload as { task_id: string; to?: string; from?: string };
      const owner = findOwner(state, p.task_id);
      if (!owner) break;
      const t = (state.tasksByOwner.get(owner) ?? []).find(
        (x) => x.task_id === p.task_id,
      );
      if (!t) break;
      const next = p.to ?? statusFromEvent(ev.type, p.from);
      t.status = next;
      t.revision += 1;
      state.states.set(owner, deriveState(state.tasksByOwner.get(owner)!));
      break;
    }
    case "run.started":
    case "run.completed":
    case "run.failed":
    case "run.timeout":
    case "run.cancelled": {
      const p = ev.payload as { task_id?: string; run_id: string };
      const owner = p.task_id ? findOwner(state, p.task_id) : undefined;
      if (!owner) break;
      const next = EVENT_STATE[ev.type];
      if (next) state.states.set(owner, next);
      break;
    }
    case "scheduler.task_dispatched": {
      const p = ev.payload as { task_id: string; agent_id: string };
      const owner = findOwner(state, p.task_id);
      if (!owner) break;
      state.states.set(owner, "queued");
      break;
    }
    default:
      break;
  }
  return true;
}

function statusFromEvent(type: string, from: string | undefined): string {
  switch (type) {
    case "task.blocked":
      return "blocked";
    case "task.review_requested":
      return "submitted";
    case "task.review_failed":
      return "rework";
    case "task.accepted":
      return "accepted";
    default:
      return from ?? "ready";
  }
}

function findOwner(state: ProjectionState, task_id: string): string | undefined {
  for (const [owner, tasks] of state.tasksByOwner) {
    if (tasks.some((t) => t.task_id === task_id)) return owner;
  }
  return undefined;
}

/**
 * 岗位 → 房间的确定绑定表。
 *
 * 房间归属体现组织结构，不是随机分配：通信工程师在验证区、复核人在验证区旁、
 * 交付工程师在交付打包区，依此类推。同一岗位永远落在同一房间，
 * 因此重放事件不会让角色在楼层里乱跳。
 *
 * 未登记的岗位按稳定哈希落到一个可驻留房间，仍保证可复现。
 */
const STATION_ROOM: Record<string, string> = {
  "user:ceo": "room_cmd",
  "agent:pm": "room_cmd",
  "agent:planner": "room_cmd",
  "agent:analyst": "room_lib",
  "agent:comm": "room_verify",
  "agent:ai_ml": "room_collab",
  "agent:ai_eval": "room_verify",
  "agent:chip_hw": "room_collab",
  "agent:chip_sde": "room_collab",
  "agent:phys_sim": "room_collab",
  "agent:chem_info": "room_collab",
  "agent:reviewer": "room_meet_a",
  "agent:qa_test": "room_meet_a",
  "agent:qa_release": "room_release",
  "auditor:trace": "room_archive",
  "agent:archivist": "room_archive",
  "agent:plat_dev": "room_meet_b",
  "service:scheduler": "room_meet_b",
  "service:delivery": "room_release",
};

/**
 * 由投影状态与场景布局生成显示模型。
 *
 * 房间落位是确定性的：同一 (agent_id, 房间) 组合总是落在同一锚点，
 * 因此重放事件不会让角色在房间里跳动 —— 这是 A07「重连后一致」的关键。
 *
 * 名册是全员而非仅在办任务的人：在册但手上没活的成员也要落在自己的工位上，
 * 呈「空闲」状态 —— 一个公司的楼层上不该只有一两个人。
 */
export function projectScene(
  state: ProjectionState,
  layout: {
    floors: import("./types").Floor[];
    /** 角色落位的楼层。默认取第一层（总部）。研究院楼层只承载能力位。 */
    station_floor_id?: string;
  },
  directory: Map<string, AgentDirectoryEntry>,
  labs: LabSlot[],
  cursor: string,
  updated_at: string,
): SceneProjection {
  const agents: AgentProjection[] = [];
  const roomOccupancy = new Map<string, number>();
  const roomAttention = new Map<string, RoomProjection["attention"]>();
  const roomSummary = new Map<string, string[]>();

  // 可驻留房间的稳定列表。角色只在总部一层落位 —— 研究院楼层承载的是
  // 学科能力位，不是岗位工位（03b「总部平面布局」与研究院模板）。
  const stationFloor =
    layout.floors.find((f) => f.floor_id === layout.station_floor_id) ??
    layout.floors[0];
  const restable = (stationFloor?.rooms ?? []).filter(
    (r) => r.restable && r.capacity > 0,
  );
  const roomById = new Map<string, import("./types").Room>();
  const anchorsByRoom = new Map<string, import("./types").Anchor[]>();
  const roomNameById = new Map<string, string>();
  for (const f of layout.floors) {
    for (const r of f.rooms) {
      roomById.set(r.room_id, r);
      roomNameById.set(r.room_id, r.name);
    }
    for (const a of f.anchors) {
      const list = anchorsByRoom.get(a.room_id) ?? [];
      list.push(a);
      anchorsByRoom.set(a.room_id, list);
    }
  }

  // 名册 = 在册全员 ∪ 手上有任务的人。
  // 在册但无任务者状态为 idle，仍占自己的工位。
  const roster = new Set<string>([
    ...directory.keys(),
    ...state.tasksByOwner.keys(),
  ]);
  // 稳定的排序键，保证同样输入得到同样输出。
  const owners = [...roster].sort();
  for (const agent_id of owners) {
    const tasks = [...(state.tasksByOwner.get(agent_id) ?? [])].sort((a, b) =>
      a.task_id.localeCompare(b.task_id),
    );
    const dir = directory.get(agent_id);
    // 在办任务：accepted 是终态，已交付的不再占用工位。
    const active = tasks.filter((t) => t.status !== "accepted");
    // 无在办任务的在册成员也上地图，此时没有主任务。
    const primary = active[0] ?? tasks[0];
    const agentState = state.states.get(agent_id) ?? "idle";
    const room = pickRoom(agent_id, restable, roomById);
    if (room) {
      roomOccupancy.set(room, (roomOccupancy.get(room) ?? 0) + 1);
      const att = attentionOf(agentState);
      const prev = roomAttention.get(room);
      if (att !== "none" && (prev === undefined || att === "blocked")) {
        roomAttention.set(room, att);
      }
      const list = roomSummary.get(room) ?? [];
      list.push(
        `${dir?.display_name ?? agent_id} · ${state.states.get(agent_id) ?? "idle"}`,
      );
      roomSummary.set(room, list);
    }
    agents.push({
      agent_id,
      display_name: dir?.display_name ?? agent_id,
      role_key: dir?.role_key ?? ROLE_KEY_BY_AGENT[agent_id] ?? "researcher",
      state: state.states.get(agent_id) ?? "idle",
      room_id: room ?? "",
      room_name: roomNameById.get(room ?? "") ?? "",
      anchor_id: anchorFor(agent_id, room, anchorsByRoom),
      parallel_count: Math.max(0, active.length - 1),
      department: dir?.department ?? "",
      primary_task: primary?.title || primary?.key || "",
      task_id: primary?.task_id ?? "",
    });
  }

  const rooms: RoomProjection[] = layout.floors.flatMap((f) =>
    f.rooms.map((room) => ({
      room,
      occupants: roomOccupancy.get(room.room_id) ?? 0,
      attention: roomAttention.get(room.room_id) ?? "none",
      summary: (roomSummary.get(room.room_id) ?? []).join("、"),
    })),
  );
  return {
    scene_version: layout.floors[0]?.floor_id ?? "",
    agents,
    rooms,
    labs,
    cursor,
    updated_at,
  };
}

function attentionOf(s: AgentState): RoomProjection["attention"] {
  switch (s) {
    case "blocked":
    case "rework":
      return "blocked";
    case "review":
      return "review";
    default:
      return "none";
  }
}

/**
 * 角色落在哪个房间。
 *
 * 优先走 STATION_ROOM 的确定绑定表 —— 岗位与房间一一对应，体现组织结构，
 * 重放事件不会让角色换房间。未登记的岗位按稳定哈希落到一个可驻留房间，
 * 同样保证可复现。
 */
function pickRoom(
  agent_id: string,
  restable: import("./types").Room[],
  roomById: Map<string, import("./types").Room>,
): string | undefined {
  const bound = STATION_ROOM[agent_id];
  if (bound) {
    const room = roomById.get(bound);
    if (room && room.restable && room.capacity > 0) return room.room_id;
  }
  const stable = hashToIndex(agent_id, restable.length);
  return restable[stable]?.room_id;
}

function anchorFor(
  agent_id: string,
  room_id: string | undefined,
  anchorsByRoom: Map<string, import("./types").Anchor[]>,
): string {
  if (!room_id) return "";
  const anchors = anchorsByRoom.get(room_id) ?? [];
  if (anchors.length === 0) return "";
  const idx = hashToIndex(agent_id, anchors.length);
  return anchors[idx]!.anchor_id;
}

/** 稳定字符串哈希（FNV-1a）。跨进程、跨浏览器结果一致。 */
export function hashToIndex(text: string, buckets: number): number {
  if (buckets <= 0) return 0;
  let h = 0x811c9dc5;
  for (let i = 0; i < text.length; i += 1) {
    h ^= text.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h % buckets;
}

export function emptyProjection(scene_version: string): SceneProjection {
  return {
    scene_version,
    agents: [],
    rooms: [],
    labs: [],
    cursor: "0",
    updated_at: "",
  };
}
