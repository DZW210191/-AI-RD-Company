// 主界面 —— 像素总部的应用外壳。
//
// 03「主界面布局」：顶部公司 / 项目 / 检索 / 待决 / 连接状态，左侧总部与研究院
// 切换，中央地图，右侧详情，底部事件流抽屉。
//
// 03b「双渲染栈集成契约」的状态流向在本文件落地：
//   服务端事件 → Event Store → Map Projection → Pixi Scene
//                                     ↓
//                              Selection Store → React Panels
// React 侧只读投影结果、只写 selection store，不直接操作 Pixi 场景对象。

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  FALLBACK_DIRECTORY,
  directoryFrom,
  directoryFromRoster,
  fetchMeetings,
  fetchProject,
  fetchReleases,
  fetchRoster,
  fetchSnapshot,
  resolveProjectId,
  setActorId,
  type MeetingSummary,
  type ProjectSummary,
  type Snapshot,
} from "./api/client";
import { loadSceneAsset } from "./data/sceneAsset";
import {
  DetailPanel,
  type DeliverySummary,
  type PanelTab,
} from "./panels/DetailPanel";
import { EventDrawer, type EventItem } from "./panels/EventDrawer";
import { MapCanvas } from "./panels/MapCanvas";
import { TreeView } from "./panels/TreeView";
import { buildTree, type TreeFloor } from "./panels/treeModel";
import {
  EventStore,
  type ConnectionStatus,
} from "./visual/eventStore";
import { STATE_BADGE, ZOOM_LEVELS, roleLabel, type ZoomLevel } from "./visual/palette";
import {
  applyEvent,
  initState,
  projectScene,
  type AgentDirectoryEntry,
  type ProjectionState,
  type ServerEvent,
} from "./visual/projection";
import { SelectionStore, type Selection } from "./visual/selection";
import type { LabSlot } from "./visual/types";
import type { PixiSceneState } from "./visual/pixiScene";

const DEFAULT_ACTOR = "user:ceo";

/** 岗位目录 → 显示名与岗位色键。服务端未提供时用静态表回退。 */
const DEPARTMENT_BY_ACTOR: Record<string, string> = {
  "user:ceo": "总经办",
  "agent:pm": "项目管理部",
  "agent:comm": "信息通信与 AI 研究院",
  "agent:reviewer": "质量验证与交付部",
  "auditor:trace": "质量验证与交付部",
  "service:scheduler": "科研工具与平台部",
  "service:delivery": "质量验证与交付部",
};

export interface AppProps {
  /** 展示的项目标识。缺省时取项目列表的第一项。 */
  projectId?: string;
  actorId?: string;
  /** 注入的连接层，测试时替换。 */
  createEventStore?: (projectId: string, onEvent: (e: ServerEvent) => void,
    onStatus: (s: ConnectionStatus) => void) => EventStore;
}

export function App({
  projectId,
  actorId = DEFAULT_ACTOR,
  createEventStore,
}: AppProps) {
  const asset = useMemo(() => loadSceneAsset(), []);
  const selectionStore = useMemo(() => new SelectionStore(), []);
  const [selection, setSelection] = useState<Selection | null>(null);
  const [zoom, setZoom] = useState<ZoomLevel>(1);
  const [floorId, setFloorId] = useState(asset.layout.floors[0]?.floor_id ?? "");
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [events, setEvents] = useState<EventItem[]>([]);
  const [status, setStatus] = useState<ConnectionStatus>("closed");
  const [error, setError] = useState<string | null>(null);
  const [reduceMotion, setReduceMotion] = useState(false);
  const [showList, setShowList] = useState(false);
  const [lastUpdate, setLastUpdate] = useState<string>("");
  const [activeProjectId, setActiveProjectId] = useState<string | null>(
    projectId ?? null,
  );
  const [projectName, setProjectName] = useState<string>("");
  const [panelTab, setPanelTab] = useState<PanelTab>("overview");
  const [query, setQuery] = useState("");
  const [meetings, setMeetings] = useState<MeetingSummary[]>([]);
  const [deliveries, setDeliveries] = useState<DeliverySummary[]>([]);
  const projRef = useRef<ProjectionState | null>(null);
  const [roster, setRoster] = useState<AgentDirectoryEntry[]>(FALLBACK_DIRECTORY);
  const [projVersion, setProjVersion] = useState(0);

  // 减少动态偏好。03b「焦点管理」：开启后过渡改为即时切换。
  useEffect(() => {
    const mq = window.matchMedia?.("(prefers-reduced-motion: reduce)");
    if (!mq) return;
    const apply = () => setReduceMotion(mq.matches);
    apply();
    mq.addEventListener?.("change", apply);
    return () => mq.removeEventListener?.("change", apply);
  }, []);

  // 选中状态订阅。React 面板只通过 store 感知选中变化。
  useEffect(
    () => selectionStore.subscribe((s) => setSelection(s)),
    [selectionStore],
  );

  // 名册。全公司在册人员，不是仅在办任务的人 —— 空闲者也占自己的工位。
  // 服务端名册不可用时退回静态表，地图不会因此空掉。
  useEffect(() => {
    let alive = true;
    fetchRoster()
      .then((r) => {
        if (!alive) return;
        const items = r.items ?? [];
        if (items.length > 0) setRoster([...directoryFromRoster(items).values()]);
      })
      .catch(() => {
        /* 名册读取失败时保留静态回退 */
      });
    return () => {
      alive = false;
    };
  }, []);

  const directory = useMemo(() => directoryFrom(roster), [roster]);

  const labs = useMemo<LabSlot[]>(() => {
    // 能力位来自地图资源（学科能力位），缺口说明取自 09 登记表，不在地图上硬编码。
    const out: LabSlot[] = [];
    for (const floor of asset.layout.floors) {
      for (const room of floor.rooms) {
        if (!room.lab_id) continue;
        out.push({
          lab_id: room.lab_id,
          name: room.name,
          discipline_code: room.discipline_code ?? "",
          availability: room.availability ?? "pending",
          gap_reason: room.gap_reason ?? "",
          anchor_id: room.room_id,
        });
      }
    }
    return out;
  }, [asset]);

  // 项目解析。未指定时取项目列表第一项；一个项目都没有时报出可执行的提示。
  useEffect(() => {
    let alive = true;
    if (projectId) {
      setActiveProjectId(projectId);
      return;
    }
    resolveProjectId()
      .then((id) => {
        if (!alive) return;
        if (id) {
          setActiveProjectId(id);
        } else {
          setError("尚未建立任何项目，请先在服务端创建项目。");
          setStatus("error");
        }
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, [projectId]);

  // 项目名。顶栏显示项目名而不是原始标识 —— 标识只作为副信息。
  useEffect(() => {
    if (!activeProjectId) return;
    let alive = true;
    fetchProject(activeProjectId)
      .then((p) => {
        if (alive) setProjectName(p.name || activeProjectId);
      })
      .catch(() => {
        if (alive) setProjectName(activeProjectId);
      });
    return () => {
      alive = false;
    };
  }, [activeProjectId]);

  // 会议与交付。两者都从时间线派生；读取失败时降级为空列表，不影响主流程。
  useEffect(() => {
    if (!activeProjectId) return;
    let alive = true;
    fetchMeetings(activeProjectId)
      .then((r) => {
        if (alive) setMeetings(r.items ?? []);
      })
      .catch(() => {
        if (alive) setMeetings([]);
      });
    fetchReleases(activeProjectId)
      .then((r) => {
        if (alive) setDeliveries(r.items ?? []);
      })
      .catch(() => {
        if (alive) setDeliveries([]);
      });
    return () => {
      alive = false;
    };
  }, [activeProjectId]);

  // 首屏：先读快照，再连 SSE（03「实时方案与性能」）。
  useEffect(() => {
    let alive = true;
    if (!activeProjectId) return;
    setActorId(actorId);
    setError(null);
    fetchSnapshot(activeProjectId)
      .then((s) => {
        if (!alive) return;
        setSnapshot(s);
        const state = initState(s);
        projRef.current = state;
        setProjVersion((v) => v + 1);
        setLastUpdate(s.server_time);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, [activeProjectId, actorId]);

  // SSE 订阅。
  useEffect(() => {
    if (!activeProjectId) return;
    let store: EventStore;
    const onEvent = (ev: ServerEvent) => {
      setEvents((prev) =>
        [...prev, {
          seq: ev.seq,
          type: ev.type,
          actor_id: ev.actor_id,
          payload: ev.payload,
          created_at: ev.created_at,
        }].slice(-200),
      );
      const state = projRef.current;
      if (!state) return;
      if (!applyEvent(state, ev)) return;
      setProjVersion((v) => v + 1);
      setLastUpdate(ev.created_at);
    };
    try {
      store = createEventStore
        ? createEventStore(activeProjectId, onEvent, setStatus)
        : new EventStore({ projectId: activeProjectId, actorId, onEvent, onStatus: setStatus });
    } catch (e) {
      setError((e as Error).message);
      return;
    }
    store.connect();
    return () => {
      store.close();
    };
  }, [activeProjectId, createEventStore]);

  const floor = asset.layout.floors.find((f) => f.floor_id === floorId);
  const roomOrder = useMemo(
    () => floor?.rooms.map((r) => r.room_id) ?? [],
    [floor],
  );

  // 投影结果。纯函数，重放同一事件序列必得同一结果（A07）。
  const scene = useMemo(() => {
    const state = projRef.current;
    if (!state) {
      return { agents: [], rooms: [] };
    }
    return projectScene(
      state,
      { floors: asset.layout.floors },
      directory,
      labs,
      snapshot?.event_cursor ?? "0",
      snapshot?.server_time ?? "",
    );
    // projVersion 是投影状态的变更信号。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [projVersion, asset, directory, labs, snapshot]);

  // 当前楼层的房间与锚点。角色的落位按楼层过滤，避免跨楼层锚点。
  const floorScene = useMemo(() => {
    const f = asset.layout.floors.find((x) => x.floor_id === floorId);
    const anchorTiles = new Map<string, { x: number; y: number }>();
    const roomTiles = new Map<string, { x: number; y: number }>();
    if (!f) return { anchorTiles, roomTiles, rooms: [], tilemap: [] };
    for (const a of f.anchors) anchorTiles.set(a.anchor_id, { x: a.x, y: a.y });
    for (const r of f.rooms) {
      roomTiles.set(r.room_id, { x: r.rect.x, y: r.rect.y });
    }
    const roomIds = new Set(f.rooms.map((r) => r.room_id));
    const rooms = scene.rooms.filter((rp) => roomIds.has(rp.room.room_id));
    return { anchorTiles, roomTiles, rooms, tilemap: f.tilemap ?? [] };
  }, [asset, floorId, scene]);

  const floorAgents = useMemo(
    () =>
      scene.agents.filter((a) => {
        if (!a.room_id) return false;
        return floorScene.roomTiles.has(a.room_id);
      }),
    [scene, floorScene],
  );

  const pixiState: PixiSceneState = useMemo(
    () => ({
      zoom,
      floorId,
      agents: floorAgents,
      rooms: floorScene.rooms,
      anchorTiles: floorScene.anchorTiles,
      roomTiles: floorScene.roomTiles,
      tilemap: floorScene.tilemap,
      tileIds: asset.layout.tile_ids ?? [],
      widthTiles: floor?.width_tiles ?? 0,
      heightTiles: floor?.height_tiles ?? 0,
    }),
    [zoom, floorId, floorAgents, floorScene, asset, floor],
  );

  const tree: TreeFloor = useMemo(
    () =>
      buildTree(
        floor?.floor_id ?? floorId,
        floor?.name ?? floorId,
        roomOrder,
        floorScene.rooms,
        floorAgents,
        labs.filter((l) => floor?.rooms.some((r) => r.room_id === l.anchor_id)),
      ),
    [floor, floorId, roomOrder, floorScene, floorAgents, labs],
  );

  const onSelect = useCallback(
    (kind: "agent" | "room" | "lab", id: string) => {
      selectionStore.select({ kind, id });
    },
    [selectionStore],
  );

  const selectedAgent = useMemo(
    () => scene.agents.find((a) => a.agent_id === selection?.id) ?? null,
    [scene, selection],
  );
  const selectedRoom = useMemo(
    () => scene.rooms.find((r) => r.room.room_id === selection?.id) ?? null,
    [scene, selection],
  );

  const closeDetail = useCallback(() => {
    // 焦点返回原元素（03b「焦点管理」）。先记住被关闭的选中目标，
    // 清除选中后再把焦点送回地图里的等价元素。
    //
    // 恢复焦点会触发地图代理按钮的 focus 事件，它会再次上报选中、把刚关闭的
    // 详情面板重新打开 —— 因此这段时间内抑制选中。
    const back = selectionStore.getReturnFocus();
    const closing = selectionStore.get();
    selectionStore.clear();
    selectionStore.suspend();
    try {
      if (back) {
        const el = document.querySelector<HTMLElement>(`[data-focus-id="${back}"]`);
        el?.focus();
        return;
      }
      if (!closing) return;
      const attr =
        closing.kind === "agent" ? "data-agent-focus" : "data-room-focus";
      const el = document.querySelector<HTMLElement>(
        `[${attr}="${closing.id}"]`,
      );
      el?.focus();
    } finally {
      selectionStore.resume();
    }
  }, [selectionStore]);

  // 全局检索：按角色名、角色标识、房间名、任务标题匹配。
  const results = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (q.length < 1) return null;
    const agents = scene.agents.filter(
      (a) =>
        a.display_name.toLowerCase().includes(q) ||
        a.agent_id.toLowerCase().includes(q) ||
        a.primary_task.toLowerCase().includes(q),
    );
    const rooms = scene.rooms.filter(
      (r) =>
        r.room.name.toLowerCase().includes(q) ||
        r.room.room_id.toLowerCase().includes(q),
    );
    const tasks = (snapshot?.tasks ?? []).filter(
      (t) =>
        t.title.toLowerCase().includes(q) ||
        t.key.toLowerCase().includes(q) ||
        t.task_id.toLowerCase().includes(q),
    );
    return { agents, rooms, tasks };
  }, [query, scene, snapshot]);

  const statusText: Record<ConnectionStatus, string> = {
    connecting: "连接中",
    open: "已连接",
    closed: "已断开",
    error: "连接异常",
  };

  const pending = pendingCount(scene.agents);

  return (
    <div className="app">
      <header className="topbar">
        <span className="topbar__brand">AI 研发公司</span>
        <span className="topbar__project">
          <span className="topbar__project-name" title={projectName}>
            {projectName || "—"}
          </span>
          <code>{activeProjectId ?? "—"}</code>
          {snapshot && <span className="muted">· {snapshot.status}</span>}
        </span>
        <label className="topbar__search">
          检索
          <input
            type="search"
            placeholder="任务、角色、房间"
            aria-label="全局检索"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
        </label>
        <span
          className={
            pending > 0 ? "topbar__pending topbar__pending--hot" : "topbar__pending"
          }
        >
          待决 {pending}
        </span>
        <span
          className={`topbar__status topbar__status--${status}`}
          data-testid="connection-status"
        >
          {statusText[status]}
          {lastUpdate && <span className="muted"> · {fmtTime(lastUpdate)}</span>}
        </span>
        <label className="topbar__motion">
          <input
            type="checkbox"
            checked={reduceMotion}
            onChange={(e) => setReduceMotion(e.target.checked)}
          />
          减少动态
        </label>
      </header>

      {error && <p className="banner banner--error">数据读取失败：{error}</p>}
      {asset.degraded && (
        <p className="banner banner--warn">
          地图资源包哈希校验未通过（登记 {asset.expected_sha256.slice(0, 12)}…，
          实测 {asset.actual_sha256.slice(0, 12)}…），已降级到纯列表视图。
        </p>
      )}

      {results && (
        <div className="results" role="dialog" aria-label="检索结果">
          <div className="results__head">检索结果</div>
          {results.agents.length === 0 &&
            results.rooms.length === 0 &&
            results.tasks.length === 0 && (
              <p className="empty">没有匹配项。</p>
            )}
          {results.agents.length > 0 && (
            <div className="results__group">
              <p className="results__group-title">角色</p>
              <ul className="rows">
                {results.agents.map((a) => (
                  <li key={a.agent_id}>
                    <button
                      type="button"
                      className="row"
                      onClick={() => {
                        onSelect("agent", a.agent_id);
                        setQuery("");
                      }}
                    >
                      <div className="row__top">
                        <span className="row__title">{a.display_name}</span>
                        <span
                          className="chip"
                          style={{ color: STATE_BADGE[a.state].color }}
                        >
                          {STATE_BADGE[a.state].icon} {STATE_BADGE[a.state].label}
                        </span>
                      </div>
                      <div className="row__meta">
                        <span>{roleLabel(a.role_key)}</span>
                        {a.primary_task && <span>{a.primary_task}</span>}
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {results.rooms.length > 0 && (
            <div className="results__group">
              <p className="results__group-title">房间</p>
              <ul className="rows">
                {results.rooms.map((r) => (
                  <li key={r.room.room_id}>
                    <button
                      type="button"
                      className="row"
                      onClick={() => {
                        onSelect("room", r.room.room_id);
                        setQuery("");
                      }}
                    >
                      <div className="row__top">
                        <span className="row__title">{r.room.name}</span>
                        <span className="chip">{r.room.zone}</span>
                      </div>
                      <div className="row__meta">
                        <span>角色 {r.occupants}</span>
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {results.tasks.length > 0 && (
            <div className="results__group">
              <p className="results__group-title">任务</p>
              <ul className="rows">
                {results.tasks.map((t) => (
                  <li key={t.task_id}>
                    <button
                      type="button"
                      className="row"
                      onClick={() => {
                        const owner = scene.agents.find((a) => a.task_id === t.task_id);
                        if (owner) onSelect("agent", owner.agent_id);
                        setQuery("");
                      }}
                    >
                      <div className="row__top">
                        <span className="row__title">{t.title || t.key}</span>
                        <span className="chip">{t.status}</span>
                      </div>
                      <div className="row__meta">
                        <span>{t.key}</span>
                      </div>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      <div className="layout">
        <nav className="side" aria-label="楼层切换">
          <p className="side__title">区域</p>
          <ul>
            {asset.layout.floors.map((f) => (
              <li key={f.floor_id}>
                <button
                  type="button"
                  className={f.floor_id === floorId ? "btn btn--on" : "btn"}
                  aria-pressed={f.floor_id === floorId}
                  data-floor-id={f.floor_id}
                  onClick={() => setFloorId(f.floor_id)}
                >
                  {f.name}
                </button>
              </li>
            ))}
          </ul>
          <div className="side__zoom">
            <p className="side__title">缩放档</p>
            {ZOOM_LEVELS.map((z) => (
              <button
                key={z}
                type="button"
                className={z === zoom ? "btn btn--on" : "btn"}
                aria-pressed={z === zoom}
                onClick={() => setZoom(z)}
              >
                {z}×
              </button>
            ))}
          </div>
          <div className="side__spacer" />
          <button
            type="button"
            className="btn"
            aria-pressed={showList}
            onClick={() => setShowList((v) => !v)}
          >
            {showList ? "隐藏列表视图" : "显示列表视图"}
          </button>
          <p className="side__hint">
            拖拽平移 · 滚轮缩放
            <br />
            <kbd>←</kbd> <kbd>→</kbd> <kbd>↑</kbd> <kbd>↓</kbd> 移动焦点
          </p>
        </nav>

        <main className="center">
          <MapCanvas
            state={pixiState}
            zoom={zoom}
            reduceMotion={reduceMotion}
            selection={selection}
            onSelect={onSelect}
            degraded={asset.degraded}
            onZoomChange={setZoom}
          />
          <div className="map__hud">
            <b>{floor?.name ?? floorId}</b>
            <span>
              {floor?.width_tiles ?? 0}×{floor?.height_tiles ?? 0} 格
            </span>
            <span>缩放 {zoom}×</span>
            <span>角色 {floorAgents.length}</span>
          </div>
          {showList && (
            <div className="center__list">
              <TreeView floor={tree} selection={selection} onSelect={onSelect} />
            </div>
          )}
        </main>

        <DetailPanel
          selection={selection}
          agent={selectedAgent}
          room={selectedRoom}
          onClose={closeDetail}
          projectId={activeProjectId}
          agents={scene.agents}
          meetings={meetings}
          deliveries={deliveries}
          tab={panelTab}
          onTabChange={setPanelTab}
        />
      </div>

      <EventDrawer
        events={events}
        agents={scene.agents}
        onSelectAgent={(id) => onSelect("agent", id)}
        onSelectTask={(taskId) => {
          const owner = scene.agents.find((a) => a.task_id === taskId);
          if (owner) onSelect("agent", owner.agent_id);
        }}
        departmentOf={(id) =>
          roster.find((e) => e.agent_id === id)?.department ??
          DEPARTMENT_BY_ACTOR[id] ??
          "未登记部门"
        }
      />
    </div>
  );
}

/** 待决事项数：阻塞与待复核的角色数。 */
function pendingCount(agents: { state: string }[]): number {
  return agents.filter((a) => a.state === "blocked" || a.state === "review")
    .length;
}

/** 时间戳 → HH:MM:SS。顶栏只关心最近更新的时刻。 */
function fmtTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleTimeString("zh-CN", { hour12: false });
}

export type { ProjectSummary };
