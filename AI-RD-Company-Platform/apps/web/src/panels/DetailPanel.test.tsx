// 详情面板测试 —— 选中角色后的信息呈现。
//
// 真实缺陷回归：在册但手上没活的成员没有 task_id，面板仍拼出
// /tasks//runs 与 /tasks/ 请求，必然 404 并显示一条无意义的报错。

import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { DetailPanel } from "./DetailPanel";
import type { AgentProjection } from "../visual/types";

const fetchTaskMock = vi.fn();
const fetchTaskRunsMock = vi.fn();

vi.mock("../api/client", async (orig) => {
  const actual = await orig<typeof import("../api/client")>();
  return {
    ...actual,
    fetchTask: (id: string) => fetchTaskMock(id),
    fetchTaskRuns: (id: string) => fetchTaskRunsMock(id),
  };
});

function agent(over: Partial<AgentProjection> = {}): AgentProjection {
  return {
    agent_id: "agent:reviewer",
    display_name: "独立复核人",
    role_key: "reviewer",
    state: "idle",
    room_id: "room_meet_a",
    room_name: "复核区",
    anchor_id: "a_meet_a_0",
    parallel_count: 0,
    department: "",
    primary_task: "",
    task_id: "",
    ...over,
  };
}

function renderPanel(agentProjection: AgentProjection) {
  return render(
    <DetailPanel
      selection={{ kind: "agent", id: agentProjection.agent_id }}
      agent={agentProjection}
      room={null}
      onClose={() => {}}
      projectId={null}
      agents={[agentProjection]}
      meetings={[]}
      deliveries={[]}
      tab="tasks"
      onTabChange={() => {}}
    />,
  );
}

describe("详情面板 · 角色", () => {
  afterEach(() => {
    cleanup();
    fetchTaskMock.mockReset();
    fetchTaskRunsMock.mockReset();
  });

  it("无 task_id 的成员不发任务请求，也不显示读取失败", async () => {
    fetchTaskMock.mockRejectedValue(new Error("should not be called"));
    fetchTaskRunsMock.mockRejectedValue(new Error("should not be called"));

    renderPanel(agent());

    await waitFor(() => {
      expect(screen.getAllByText("独立复核人").length).toBeGreaterThan(0);
    });
    expect(fetchTaskMock).not.toHaveBeenCalled();
    expect(fetchTaskRunsMock).not.toHaveBeenCalled();
    expect(screen.queryByText(/任务详情读取失败/)).toBeNull();
  });

  it("有 task_id 的成员照常拉取任务与运行记录", async () => {
    fetchTaskMock.mockResolvedValue({
      task_id: "task_a",
      key: "T-1",
      title: "链路仿真",
      status: "accepted",
      owner_agent_id: "agent:comm",
      criterion_ids: [],
      blocked_reason: null,
      revision: 1,
    });
    fetchTaskRunsMock.mockResolvedValue({ items: [] });

    renderPanel(agent({ agent_id: "agent:comm", display_name: "通信工程师", task_id: "task_a" }));

    await waitFor(() => {
      expect(fetchTaskMock).toHaveBeenCalledWith("task_a");
      expect(fetchTaskRunsMock).toHaveBeenCalledWith("task_a");
    });
  });
});
