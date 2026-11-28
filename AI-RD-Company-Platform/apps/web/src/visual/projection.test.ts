// 投影层测试 —— A07「2D 状态一致」与 03b「事件一致性」。
//
// 核心判定：重放同一事件序列必得同一结果；重复与乱序事件被丢弃；
// 较新版本应用、较旧版本跳过。

import { describe, expect, it } from "vitest";

import {
  applyEvent,
  hashToIndex,
  initState,
  projectScene,
  type ProjectSnapshot,
  type ServerEvent,
} from "./projection";
import type { Floor } from "./types";

const FLOORS: Floor[] = [
  {
    floor_id: "hq_f0",
    name: "总部一层",
    tileset_id: "atlas_hq_interior_v1.0",
    width_tiles: 48,
    height_tiles: 32,
    rooms: [
      {
        room_id: "room_cmd",
        name: "总部指挥台",
        rect: { x: 3, y: 4, w: 11, h: 6 },
        zone: "command",
        restable: true,
        capacity: 4,
      },
      {
        room_id: "room_lib",
        name: "资料区",
        rect: { x: 3, y: 12, w: 11, h: 6 },
        zone: "office",
        restable: true,
        capacity: 6,
      },
    ],
    anchors: [
      { anchor_id: "a_cmd_0", room_id: "room_cmd", x: 6, y: 8 },
      { anchor_id: "a_cmd_1", room_id: "room_cmd", x: 9, y: 8 },
      { anchor_id: "a_lib_0", room_id: "room_lib", x: 6, y: 16 },
      { anchor_id: "a_lib_1", room_id: "room_lib", x: 9, y: 16 },
    ],
  },
];

const DIRECTORY = new Map([
  ["agent:pm", { agent_id: "agent:pm", display_name: "项目经理", role_key: "pm" }],
  ["agent:comm", { agent_id: "agent:comm", display_name: "通信工程师", role_key: "researcher" }],
]);

function snapshot(): ProjectSnapshot {
  return {
    project_id: "proj_demo",
    status: "active",
    revision: 3,
    tasks: [
      {
        task_id: "task_a",
        key: "T-1",
        title: "链路仿真",
        status: "running",
        owner_id: "agent:comm",
        revision: 1,
      },
      {
        task_id: "task_b",
        key: "T-2",
        title: "打包",
        status: "ready",
        owner_id: "agent:pm",
        revision: 1,
      },
    ],
    blockers: [],
    budget: { amount: 100, used: 10 },
    event_cursor: "12",
    server_time: "2026-11-28T00:00:00Z",
  };
}

function ev(seq: number, type: string, payload: Record<string, unknown>): ServerEvent {
  return {
    event_id: `ev_${seq}`,
    seq,
    type,
    actor_id: "service:scheduler",
    payload,
    created_at: "2026-11-28T00:00:00Z",
  };
}

describe("投影层", () => {
  it("快照建立基线：每个负责人有一个显示状态", () => {
    const state = initState(snapshot());
    expect(state.states.get("agent:comm")).toBe("running");
    expect(state.states.get("agent:pm")).toBe("idle");
  });

  it("状态优先级：阻塞 > 返工 > 运行 > 待复核 > 排队", () => {
    const s = snapshot();
    s.tasks.push({
      task_id: "task_c",
      key: "T-3",
      title: "被打断",
      status: "blocked",
      owner_id: "agent:pm",
      revision: 1,
    });
    const state = initState(s);
    expect(state.states.get("agent:pm")).toBe("blocked");
  });

  it("重复事件被丢弃", () => {
    const state = initState(snapshot());
    const e = ev(20, "task.transitioned", {
      task_id: "task_a",
      from: "running",
      to: "submitted",
    });
    expect(applyEvent(state, e)).toBe(true);
    expect(applyEvent(state, e)).toBe(false);
  });

  it("乱序的旧事件被跳过", () => {
    const state = initState(snapshot());
    applyEvent(state, ev(30, "task.transitioned", { task_id: "task_a", to: "submitted" }));
    expect(applyEvent(state, ev(29, "task.transitioned", { task_id: "task_a", to: "rework" }))).toBe(false);
    const scene = projectScene(state, { floors: FLOORS }, DIRECTORY, [], "30", "t");
    expect(scene.agents.find((a) => a.agent_id === "agent:comm")?.state).toBe("review");
  });

  it("重放同一事件序列得到同一结果（A07）", () => {
    const seq = [
      ev(1, "task.transitioned", { task_id: "task_a", to: "submitted" }),
      ev(2, "run.started", { task_id: "task_b", run_id: "run_1" }),
      ev(3, "task.review_failed", { task_id: "task_a" }),
    ];
    const run = (): string => {
      const state = initState(snapshot());
      for (const e of seq) applyEvent(state, e);
      const scene = projectScene(state, { floors: FLOORS }, DIRECTORY, [], "3", "t");
      return JSON.stringify(scene.agents);
    };
    expect(run()).toBe(run());
  });

  it("房间落位确定：同一 agent 总是落在同一房间与锚点", () => {
    const state = initState(snapshot());
    const a = projectScene(state, { floors: FLOORS }, DIRECTORY, [], "0", "t");
    const b = projectScene(state, { floors: FLOORS }, DIRECTORY, [], "0", "t");
    const pick = (s: typeof a) =>
      s.agents.find((x) => x.agent_id === "agent:comm");
    expect(pick(a)?.room_id).toBe(pick(b)?.room_id);
    expect(pick(a)?.anchor_id).toBe(pick(b)?.anchor_id);
  });

  it("稳定哈希跨调用一致", () => {
    expect(hashToIndex("agent:comm", 4)).toBe(hashToIndex("agent:comm", 4));
    expect(hashToIndex("agent:comm", 4)).toBeLessThan(4);
    expect(hashToIndex("", 1)).toBe(0);
  });

  it("投影带出 task_id：可从地图状态跳到原始任务", () => {
    const state = initState(snapshot());
    const scene = projectScene(state, { floors: FLOORS }, DIRECTORY, [], "0", "t");
    const comm = scene.agents.find((a) => a.agent_id === "agent:comm");
    expect(comm?.task_id).toBe("task_a");
    expect(comm?.primary_task).toBe("链路仿真");
  });

  it("并行任务数 = 名下任务数 - 1", () => {
    const s = snapshot();
    s.tasks.push({
      task_id: "task_d",
      key: "T-4",
      title: "并行项",
      status: "running",
      owner_id: "agent:comm",
      revision: 1,
    });
    const state = initState(s);
    const scene = projectScene(state, { floors: FLOORS }, DIRECTORY, [], "0", "t");
    expect(scene.agents.find((a) => a.agent_id === "agent:comm")?.parallel_count).toBe(1);
  });
});
