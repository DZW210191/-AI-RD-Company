// 事件存储：SSE 订阅 + 断线重连 + 游标对齐。
//
// 03b「双渲染栈集成契约」：服务端事件 → Event Store → Map Projection。
// Event Store 只负责按 seq 增量维护事件流与游标，不做任何业务解释。
//
// A07「断线重连后与快照一致」的要求落在这里：
//   重连时把本地已处理的最大 seq 作为 since_seq 补齐，服务端补发缺口事件。

import eventTypesRaw from "../data/eventTypes.json";
import type { ServerEvent } from "./projection";

/**
 * 契约事件类型全集。
 *
 * 服务端按 SSE 规范发具名帧 `event: <类型>`，浏览器只把无类型帧交给
 * onmessage —— 具名帧必须按类型逐个注册监听，否则事件全被丢弃。
 */
const EVENT_TYPES = (eventTypesRaw as { types: string[] }).types;

export interface EventStoreOptions {
  projectId: string;
  /** 事件接收回调。 */
  onEvent: (ev: ServerEvent) => void;
  /** 连接状态变化回调。 */
  onStatus?: (status: ConnectionStatus) => void;
  /** 请求基址，默认同源 /api。 */
  baseUrl?: string;
  /** 主体标识。 */
  actorId?: string;
}

export type ConnectionStatus = "connecting" | "open" | "closed" | "error";

/** 重连退避上限（毫秒）。 */
const MAX_BACKOFF_MS = 10_000;

/**
 * 事件存储。
 *
 * 断线期间不丢事件：重连请求携带 since_seq，服务端从该游标之后补发，
 * 前端逐条应用并更新本地游标。
 */
export class EventStore {
  private source: EventSource | null = null;
  private closed = false;
  private backoff = 500;
  private retryTimer: ReturnType<typeof setTimeout> | null = null;
  /** 已处理的最大 seq。 */
  private cursor = 0;
  private status: ConnectionStatus = "closed";

  constructor(private readonly options: EventStoreOptions) {}

  getCursor(): number {
    return this.cursor;
  }

  getStatus(): ConnectionStatus {
    return this.status;
  }

  /** 建立连接。重复调用会先关闭旧连接。 */
  connect(): void {
    if (this.closed) return;
    this.teardownSource();
    this.setStatus("connecting");
    const base = this.options.baseUrl ?? "/api/v1";
    // EventSource 不能自定义请求头，主体标识只能走查询参数，服务端据此解析。
    const url =
      `${base}/projects/${encodeURIComponent(this.options.projectId)}/events` +
      `?since_seq=${this.cursor}` +
      (this.options.actorId
        ? `&actor_id=${encodeURIComponent(this.options.actorId)}`
        : "");
    const source = new EventSource(url, {
      withCredentials: false,
    } as EventSourceInit);
    this.source = source;

    source.onopen = () => {
      this.backoff = 500;
      this.setStatus("open");
    };
    source.onerror = () => {
      // EventSource 自带重连，但服务端可能已关闭；统一走自己的退避重连，
      // 带上最新游标保证补齐。
      this.setStatus("error");
      this.teardownSource();
      this.scheduleReconnect();
    };
    source.onmessage = (ev) => this.handleMessage(ev as MessageEvent<string>);
    // 具名帧：按契约事件类型逐个注册，否则 onmessage 收不到。
    for (const type of EVENT_TYPES) {
      source.addEventListener(type, (ev) =>
        this.handleMessage(ev as MessageEvent<string>),
      );
    }
  }

  /**
   * 处理一帧 SSE 数据。
   *
   * 服务端用 `event: <type>` 指定事件类型，因此除默认 message 外还需
   * 监听具名事件。这里统一注册一个通配处理器。
   */
  private handleMessage(ev: MessageEvent<string>): void {
    let parsed: ServerEvent;
    try {
      parsed = JSON.parse(ev.data) as ServerEvent;
    } catch {
      return;
    }
    if (typeof parsed.seq !== "number") return;
    // 重复与乱序事件在此丢弃 —— 投影层只接受严格递增的 seq。
    if (parsed.seq <= this.cursor) return;
    this.cursor = parsed.seq;
    this.options.onEvent(parsed);
  }

  /** 关闭连接，不再重连。 */
  close(): void {
    this.closed = true;
    if (this.retryTimer !== null) {
      clearTimeout(this.retryTimer);
      this.retryTimer = null;
    }
    this.teardownSource();
    this.setStatus("closed");
  }

  private teardownSource(): void {
    if (!this.source) return;
    this.source.onopen = null;
    this.source.onerror = null;
    this.source.onmessage = null;
    this.source.close();
    this.source = null;
  }

  private scheduleReconnect(): void {
    if (this.closed || this.retryTimer !== null) return;
    const delay = this.backoff;
    this.backoff = Math.min(this.backoff * 2, MAX_BACKOFF_MS);
    this.retryTimer = setTimeout(() => {
      this.retryTimer = null;
      this.connect();
    }, delay);
  }

  private setStatus(status: ConnectionStatus): void {
    if (this.status === status) return;
    this.status = status;
    this.options.onStatus?.(status);
  }
}

/**
 * 解析 SSE 文本流为事件帧。
 *
 * 服务端的帧格式是 `id: <seq>\nevent: <type>\ndata: <json>`，
 * 本函数是纯解析，供测试与降级（fetch 流式）路径复用。
 */
export function parseSseChunk(buffer: string): {
  events: Array<{ id: string; type: string; data: string }>;
  rest: string;
} {
  const events: Array<{ id: string; type: string; data: string }> = [];
  const normalized = buffer.replace(/\r\n/g, "\n");
  const parts = normalized.split("\n\n");
  const rest = parts.pop() ?? "";
  for (const part of parts) {
    let id = "";
    let type = "message";
    const dataLines: string[] = [];
    for (const line of part.split("\n")) {
      if (line.startsWith(":")) continue; // keepalive
      const idx = line.indexOf(":");
      if (idx < 0) continue;
      const field = line.slice(0, idx);
      const value = line.slice(idx + 1).replace(/^ /, "");
      if (field === "id") id = value;
      else if (field === "event") type = value;
      else if (field === "data") dataLines.push(value);
    }
    if (dataLines.length === 0) continue;
    events.push({ id, type, data: dataLines.join("\n") });
  }
  return { events, rest };
}
