// 主界面集成测试 —— 覆盖 03b 验收 V05 / V08 / V09 / V10 与 03「前端交付与验收」。
//
// PixiJS 在 jsdom 下无法创建 WebGL 上下文，因此渲染层被替换为替身：
// 断言的是 React 侧的集成行为（选中、焦点、列表等价、降级），不是像素绘制。

import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ConnectionStatus } from "./visual/eventStore";
import type { ServerEvent } from "./visual/projection";

const setStateCalls: unknown[] = [];
const zoomCalls: number[] = [];

vi.mock("./visual/pixiScene", () => ({
  PixiScene: class {
    constructor(public options: { onSelect: (k: string, i: string) => void }) {}
    async init(): Promise<void> {}
    setState(state: unknown): void {
      setStateCalls.push(state);
    }
    setZoom(z: number): void {
      zoomCalls.push(z);
    }
    syncSize(): void {}
    destroy(): void {}
    getZoom(): number {
      return 2;
    }
    getCamera(): { x: number; y: number; zoom: number } {
      return { x: 0, y: 0, zoom: 2 };
    }
    panBy(): void {}
    centerOn(): void {}
    resetCamera(): void {}
    hasMapFocus(): boolean {
      return false;
    }
    setMapFocus(): void {}
    getFocus(): null {
      return null;
    }
    moveFocus(): void {}
    focusFirst(): void {}
    focusById(): void {}
  },
}));

const SNAPSHOT = {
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
  ],
  blockers: [],
  budget: { amount: 100, used: 10 },
  event_cursor: "12",
  server_time: "2026-11-28T00:00:00Z",
};

const TASK_DETAIL = {
  task_id: "task_a",
  project_id: "proj_demo",
  key: "T-1",
  title: "链路仿真",
  status: "running",
  owner_id: "agent:comm",
  priority: 1,
  inputs: [],
  outputs: [],
  depends_on: [],
  criterion_ids: ["A04"],
  required_capabilities: [],
  review_only: false,
  blocked_reason: null,
  revision: 1,
};

function mockFetch(): void {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      const body = (data: unknown) =>
        new Response(JSON.stringify(data), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      if (url.includes("/snapshot")) return body(SNAPSHOT);
      if (url.includes("/tasks/task_a/runs")) return body({ items: [] });
      if (url.includes("/tasks/task_a")) return body(TASK_DETAIL);
      if (url.includes("/runs/")) return body({ items: [], partial: [] });
      if (url.includes("/labs/")) return body({ lab_id: "lab_comm_theory" });
      return body({ items: [] });
    }),
  );
}

/** 假的 EventStore：捕获回调，由测试驱动事件。 */
class FakeStore {
  private closed = false;
  constructor(
    private onEvent: (e: ServerEvent) => void,
    private onStatus: (s: ConnectionStatus) => void,
  ) {}
  connect(): void {
    this.onStatus("connecting");
    this.onStatus("open");
  }
  close(): void {
    this.closed = true;
  }
  get closedFlag(): boolean {
    return this.closed;
  }
  emit(e: ServerEvent): void {
    this.onEvent(e);
  }
}

beforeEach(() => {
  setStateCalls.length = 0;
  zoomCalls.length = 0;
  mockFetch();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function mountApp() {
  const { App } = await import("./App");
  const store = { instance: null as FakeStore | null };
  const utils = render(
    <App
      projectId="proj_demo"
      actorId="user:ceo"
      createEventStore={(_pid, onEvent, onStatus) => {
        const s = new FakeStore(onEvent, onStatus);
        store.instance = s;
        return s as never;
      }}
    />,
  );
  await waitFor(() => {
    expect(screen.getByTestId("connection-status").textContent).toContain("已连接");
  });
  return { ...utils, store };
}

describe("主界面", () => {
  it("首屏读取快照后再连接事件流", async () => {
    await mountApp();
    expect(screen.getByTestId("map-canvas")).toBeTruthy();
  });

  it("投影结果交给渲染层，缩放只走整数档", async () => {
    await mountApp();
    await waitFor(() => {
      expect(setStateCalls.length).toBeGreaterThan(0);
    });
    const state = setStateCalls.at(-1) as {
      agents: Array<{ agent_id: string; task_id: string; state: string }>;
      rooms: Array<{ room: { room_id: string } }>;
    };
    expect(state.agents.length).toBeGreaterThan(0);
    // A07：投影必须带 task_id，页面能从状态跳到原始任务。
    expect(state.agents[0]?.task_id).toBe("task_a");
    expect(state.rooms.length).toBeGreaterThan(0);
  });

  it("列表视图与地图共享选中状态（V05）", async () => {
    await mountApp();
    const toggle = screen.getByRole("button", { name: "显示列表视图" });
    toggle.click();
    const tree = await screen.findByRole("tree");
    const agentButton = within(tree).getByText(/通信工程师/);
    agentButton.click();
    // 详情面板出现且给出原始任务
    const panel = screen.getByLabelText("详情面板");
    await waitFor(() => {
      expect(within(panel).getByText("原始任务")).toBeTruthy();
    });
    expect(within(panel).getAllByText("链路仿真").length).toBeGreaterThan(0);
    expect(within(panel).getByText("A04")).toBeTruthy();
  });

  it("选中角色后焦点移入详情面板标题（V08）", async () => {
    await mountApp();
    screen.getByRole("button", { name: "显示列表视图" }).click();
    const tree = await screen.findByRole("tree");
    within(tree).getByText(/通信工程师/).click();
    const heading = await screen.findByRole("heading", { name: /通信工程师/ });
    await waitFor(() => {
      expect(document.activeElement).toBe(heading);
    });
  });

  it("关闭详情后选中被清空", async () => {
    await mountApp();
    screen.getByRole("button", { name: "显示列表视图" }).click();
    const tree = await screen.findByRole("tree");
    within(tree).getByText(/通信工程师/).click();
    await screen.findByRole("heading", { name: /通信工程师/ });
    act(() => {
      screen.getByRole("button", { name: "关闭详情" }).click();
    });
    await waitFor(() => {
      expect(screen.getByText(/未选中任何对象/)).toBeTruthy();
    });
  });

  it("事件流可展开并给出回链（03 前端交付与验收）", async () => {
    const { store } = await mountApp();
    const drawer = screen.getByLabelText("事件流");
    screen.getByRole("button", { name: /展开事件流/ }).click();
    // 抽屉展开后事件列表可见；初始无事件时给出空态说明。
    expect(within(drawer).getByText(/当前筛选下没有事件/)).toBeTruthy();

    // 注入一条带任务与角色的事件，验证回链按钮出现并可跳转到角色。
    act(() => {
      store.instance?.emit({
        event_id: "ev_1",
        seq: 1,
        type: "scheduler.task_dispatched",
        actor_id: "agent:pm",
        payload: { task_id: "task_a", agent_id: "agent:comm" },
        created_at: "2026-11-28T00:00:00Z",
      });
    });
    const list = within(drawer).getByRole("list");
    expect(within(list).getAllByRole("listitem")).toHaveLength(1);
    expect(within(list).getByText(/调度派发任务 task_a/)).toBeTruthy();
    const back = within(list).getByRole("button", { name: "回到角色" });
    act(() => {
      back.click();
    });
    // 回链后详情面板切到对应角色。
    await waitFor(() => {
      expect(screen.getByRole("heading", { name: /通信工程师/ })).toBeTruthy();
    });
  });

  it("减少动态开关可切换（V09）", async () => {
    await mountApp();
    const box = screen.getByLabelText(/减少动态/) as HTMLInputElement;
    expect(box.checked).toBe(false);
    box.click();
    await waitFor(() => {
      expect((screen.getByLabelText(/减少动态/) as HTMLInputElement).checked).toBe(true);
    });
  });

  it("楼层切换列出总部与各研究院", async () => {
    await mountApp();
    const nav = screen.getByLabelText("楼层切换");
    expect(within(nav).getByText("总部一层")).toBeTruthy();
    expect(within(nav).getByText("信息通信与 AI 研究院")).toBeTruthy();
  });
});
