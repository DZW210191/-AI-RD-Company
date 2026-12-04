// 焦点代理层测试 —— 03b「焦点管理」与可点击性。
//
// 真实缺陷回归：房间矩形代理按钮覆盖整个房间，角色站在房间里，
// 若两者同层，房间按钮会拦截角色按钮的指针事件 —— 点角色点不动。
// 修复方式是分层：角色代理 z-index 高于房间代理。

import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { describe, expect, it } from "vitest";

import { PixiScene } from "./pixiScene";
import type { AgentProjection, RoomProjection } from "./types";

const AGENT: AgentProjection = {
  agent_id: "agent:comm",
  display_name: "通信工程师",
  role_key: "researcher",
  state: "running",
  room_id: "room_verify",
  room_name: "验证区",
  anchor_id: "a_verify_0",
  parallel_count: 0,
  department: "工程部",
  primary_task: "链路仿真",
  task_id: "task_a",
};

const ROOM: RoomProjection = {
  room: {
    room_id: "room_verify",
    name: "验证区",
    rect: { x: 3, y: 12, w: 11, h: 6 },
    zone: "office",
    restable: true,
    capacity: 4,
  },
  occupants: 1,
  attention: "none",
  summary: "",
};

/**
 * 构造一个只含焦点代理层的场景实例。
 *
 * Pixi 的 Application.init 需要 WebGL，jsdom 里不可用 —— 这里绕开渲染，
 * 直接装配焦点层所需的最小状态，验证代理按钮的分层与标签。
 */
function sceneWithFocusLayer(): {
  scene: PixiScene;
  layer: HTMLDivElement;
} {
  const scene = new PixiScene({
    container: document.createElement("div"),
    onSelect: () => {},
    reduceMotion: true,
  });
  const layer = document.createElement("div");
  layer.className = "map__focus";
  const inner = scene as unknown as {
    focusLayer: HTMLDivElement | null;
    focusables: Array<{ kind: "agent" | "room"; id: string }>;
    agents: unknown[];
    state: unknown;
    zoom: number;
    renderFocusLayer(): void;
  };
  inner.focusLayer = layer;
  inner.focusables = [
    { kind: "agent", id: AGENT.agent_id },
    { kind: "room", id: ROOM.room.room_id },
  ];
  inner.agents = [
    {
      agent: AGENT,
      screen: { x: 100, y: 200 },
      tile: { x: 6, y: 16 },
      badge: { x: 100, y: 186 },
      parallelBadge: null,
    },
  ];
  inner.state = { rooms: [ROOM] };
  inner.zoom = 1;
  inner.renderFocusLayer();
  return { scene, layer };
}

describe("焦点代理层", () => {
  it("角色代理与房间代理带不同的分层类", () => {
    const { layer } = sceneWithFocusLayer();
    const agentBtn = layer.querySelector<HTMLElement>(".map__focusable--agent");
    const roomBtn = layer.querySelector<HTMLElement>(".map__focusable--room");
    expect(agentBtn).toBeTruthy();
    expect(roomBtn).toBeTruthy();
    expect(agentBtn?.classList.contains("map__focusable")).toBe(true);
    expect(roomBtn?.classList.contains("map__focusable")).toBe(true);
  });

  it("角色代理在房间代理之上（房间矩形不拦截角色点击）", () => {
    const { layer } = sceneWithFocusLayer();
    const agentBtn = layer.querySelector<HTMLElement>(".map__focusable--agent")!;
    const roomBtn = layer.querySelector<HTMLElement>(".map__focusable--room")!;
    // 层叠顺序由 CSS 类决定，断言类分层关系而不是内联样式。
    expect(agentBtn.className).toContain("map__focusable--agent");
    expect(roomBtn.className).toContain("map__focusable--room");
    expect(agentBtn.className).not.toBe(roomBtn.className);
  });

  it("代理按钮带无障碍标签与数据标识", () => {
    const { layer } = sceneWithFocusLayer();
    const agentBtn = layer.querySelector<HTMLElement>(".map__focusable--agent")!;
    const roomBtn = layer.querySelector<HTMLElement>(".map__focusable--room")!;
    expect(agentBtn.getAttribute("aria-label")).toContain("通信工程师");
    expect(agentBtn.dataset.agentFocus).toBe("agent:comm");
    expect(roomBtn.getAttribute("aria-label")).toBe("验证区");
    expect(roomBtn.dataset.roomFocus).toBe("room_verify");
  });

  it("点击角色代理上抛 agent 选中事件", () => {
    const selected: Array<[string, string]> = [];
    const scene = new PixiScene({
      container: document.createElement("div"),
      onSelect: (kind, id) => selected.push([kind, id]),
      reduceMotion: true,
    });
    const layer = document.createElement("div");
    const inner = scene as unknown as {
      focusLayer: HTMLDivElement | null;
      focusables: Array<{ kind: "agent" | "room"; id: string }>;
      agents: unknown[];
      state: unknown;
      zoom: number;
      renderFocusLayer(): void;
    };
    inner.focusLayer = layer;
    inner.focusables = [{ kind: "agent", id: AGENT.agent_id }];
    inner.agents = [
      {
        agent: AGENT,
        screen: { x: 100, y: 200 },
        tile: { x: 6, y: 16 },
        badge: { x: 100, y: 186 },
        parallelBadge: null,
      },
    ];
    inner.state = { rooms: [] };
    inner.zoom = 1;
    inner.renderFocusLayer();

    const btn = layer.querySelector<HTMLElement>(".map__focusable--agent")!;
    btn.click();
    expect(selected).toEqual([["agent", "agent:comm"]]);
  });

  it("样式表把角色代理压在房间代理之上", () => {
    // 层叠顺序由 CSS 的 z-index 决定。断言样式表里 agent 的 z-index
    // 大于 room，否则房间矩形会盖住角色按钮、拦截点击。
    const css = readFileSync(resolve(process.cwd(), "src/styles.css"), "utf8");
    const zOf = (cls: string): number => {
      const re = new RegExp(`\\.${cls}\\s*\\{[^}]*z-index:\\s*(\\d+)`, "m");
      const m = css.match(re);
      expect(m, `样式表缺少 .${cls} 的 z-index`).toBeTruthy();
      return Number(m![1]);
    };
    expect(zOf("map__focusable--agent")).toBeGreaterThan(zOf("map__focusable--room"));
  });
});
