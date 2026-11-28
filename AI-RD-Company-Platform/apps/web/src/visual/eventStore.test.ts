// 事件存储测试 —— A07「断线重连后与快照一致」。
//
// 判定：重连时把本地已处理的最大 seq 作为 since_seq 补齐；
// 重复与乱序事件在投影层之前就被丢弃。

import { describe, expect, it, vi } from "vitest";

import { EventStore, parseSseChunk } from "./eventStore";
import type { ServerEvent } from "./projection";

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((ev: MessageEvent<string>) => void) | null = null;
  closed = false;
  url: string;

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  close(): void {
    this.closed = true;
  }
}

function install(): void {
  FakeEventSource.instances = [];
  (globalThis as unknown as { EventSource: unknown }).EventSource = FakeEventSource;
}

function serverEvent(seq: number): ServerEvent {
  return {
    event_id: `ev_${seq}`,
    seq,
    type: "task.transitioned",
    actor_id: "service:scheduler",
    payload: { task_id: "task_a", to: "submitted" },
    created_at: "2026-11-28T00:00:00Z",
  };
}

describe("事件存储", () => {
  it("连接时携带 since_seq 游标", () => {
    install();
    const store = new EventStore({
      projectId: "proj_demo",
      onEvent: () => {},
    });
    store.connect();
    expect(FakeEventSource.instances[0]?.url).toContain("since_seq=0");
    store.close();
  });

  it("收到事件后游标推进，重连时带上新游标", () => {
    install();
    const seen: ServerEvent[] = [];
    const store = new EventStore({
      projectId: "proj_demo",
      onEvent: (e) => seen.push(e),
    });
    store.connect();
    const src = FakeEventSource.instances[0]!;
    src.onmessage?.({
      data: JSON.stringify(serverEvent(7)),
    } as MessageEvent<string>);
    expect(store.getCursor()).toBe(7);
    expect(seen).toHaveLength(1);

    // 触发断线 → 重连
    vi.useFakeTimers();
    src.onerror?.();
    vi.advanceTimersByTime(600);
    vi.useRealTimers();
    const next = FakeEventSource.instances[1];
    expect(next?.url).toContain("since_seq=7");
    store.close();
  });

  it("重复与乱序事件被丢弃", () => {
    install();
    const seen: ServerEvent[] = [];
    const store = new EventStore({
      projectId: "proj_demo",
      onEvent: (e) => seen.push(e),
    });
    store.connect();
    const src = FakeEventSource.instances[0]!;
    src.onmessage?.({ data: JSON.stringify(serverEvent(5)) } as MessageEvent<string>);
    src.onmessage?.({ data: JSON.stringify(serverEvent(5)) } as MessageEvent<string>);
    src.onmessage?.({ data: JSON.stringify(serverEvent(3)) } as MessageEvent<string>);
    expect(seen.map((e) => e.seq)).toEqual([5]);
    store.close();
  });

  it("连接状态变化被上报", () => {
    install();
    const states: string[] = [];
    const store = new EventStore({
      projectId: "proj_demo",
      onEvent: () => {},
      onStatus: (s) => states.push(s),
    });
    store.connect();
    FakeEventSource.instances[0]!.onopen?.();
    expect(states).toEqual(["connecting", "open"]);
    store.close();
    expect(states).toContain("closed");
  });

  it("close 之后不再重连", () => {
    install();
    const store = new EventStore({
      projectId: "proj_demo",
      onEvent: () => {},
    });
    store.connect();
    store.close();
    const before = FakeEventSource.instances.length;
    store.connect();
    expect(FakeEventSource.instances.length).toBe(before);
  });
});

describe("SSE 解析", () => {
  it("解析 id / event / data 三段帧", () => {
    const { events, rest } = parseSseChunk(
      "id: 12\nevent: task.transitioned\ndata: {\"a\":1}\n\n",
    );
    expect(events).toHaveLength(1);
    expect(events[0]?.id).toBe("12");
    expect(events[0]?.type).toBe("task.transitioned");
    expect(events[0]?.data).toBe('{"a":1}');
    expect(rest).toBe("");
  });

  it("保留不完整片段到下次", () => {
    const { events, rest } = parseSseChunk("id: 1\nevent: x\ndata: {");
    expect(events).toHaveLength(0);
    expect(rest).toBe("id: 1\nevent: x\ndata: {");
  });

  it("忽略 keepalive 注释", () => {
    const { events } = parseSseChunk(": keepalive\n\n");
    expect(events).toHaveLength(0);
  });

  it("多行 data 合并", () => {
    const { events } = parseSseChunk("id: 3\ndata: a\ndata: b\n\n");
    expect(events[0]?.data).toBe("a\nb");
  });
});
