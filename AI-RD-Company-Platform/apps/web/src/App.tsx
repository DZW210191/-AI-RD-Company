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
  fetchSnapshot,
  setActorId,
  type Snapshot,
} from "./api/client";
import { loadSceneAsset } from "./data/sceneAsset";
import { DetailPanel } from "./panels/DetailPanel";
import { EventDrawer, type EventItem } from "./panels/EventDrawer";
import { MapCanvas } from "./panels/MapCanvas";
import { TreeView } from "./panels/TreeView";
import { buildTree, type TreeFloor } from "./panels/treeModel";
import {
  EventStore,
  type ConnectionStatus,
} from "./visual/eventStore";
import { ZOOM_LEVELS, type ZoomLevel } from "./visual/palette";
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

const DEFAULT_PROJECT = "proj_demo";
const DEFAULT_ACTOR = "user:ceo";

/** 岗位目录 → 显示名与岗位色键。服务端未提供时用静态表回退。 */
const DEPARTMENT_BY_ACTOR: Record<string, string> = {
  "user:ceo": "总经办",
  "agent:pm": "项目管理部",
  "agent:comm": "信息通信与 AI 研究院",
  "agent:reviewer": "质量验证与交付部",
  "auditor:trace": "质量验证与交付部",
  "service:scheduler": "科研工具与平台部",
};

export interface AppProps {
  projectId?: string;
  actorId?: string;
  /** 注入的连接层，测试时替换。 */
  createEventStore?: (projectId: string, onEvent: (e: ServerEvent) => void,
    onStatus: (s: ConnectionStatus) => void) => EventStore;
}

export function App({
  projectId = DEFAULT_PROJECT,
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
  const projRef = useRef<ProjectionState | null>(null);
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

  const directory = useMemo(() => {
    const map = new Map<string, AgentDirectoryEntry>();
    for (const e of FALLBACK_DIRECTORY) map.set(e.agent_id, e);
    return map;
  }, []);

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

  // 首屏：先读快照，再连 SSE（03「实时方案与性能」）。
  useEffect(() => {
    let alive = true;
    setActorId(actorId);
    setError(null);
    fetchSnapshot(projectId)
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
  }, [projectId, actorId]);

  // SSE 订阅。
  useEffect(() => {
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
        ? createEventStore(projectId, onEvent, setStatus)
        : new EventStore({ projectId, onEvent, onStatus: setStatus });
    } catch (e) {
      setError((e as Error).message);
      return;
    }
    store.connect();
    return () => {
      store.close();
    };
  }, [projectId, createEventStore]);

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
    if (!f) return { anchorTiles, roomTiles, rooms: [] };
    for (const a of f.anchors) anchorTiles.set(a.anchor_id, { x: a.x, y: a.y });
    for (const r of f.rooms) {
      roomTiles.set(r.room_id, { x: r.rect.x, y: r.rect.y });
    }
    const roomIds = new Set(f.rooms.map((r) => r.room_id));
    const rooms = scene.rooms.filter((rp) => roomIds.has(rp.room.room_id));
    return { anchorTiles, roomTiles, rooms };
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
      agents: floorAgents,
      rooms: floorScene.rooms,
      anchorTiles: floorScene.anchorTiles,
      roomTiles: floorScene.roomTiles,
    }),
    [zoom, floorAgents, floorScene],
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
    const back = selectionStore.getReturnFocus();
    selectionStore.clear();
    if (back) {
      const el = document.querySelector<HTMLElement>(`[data-focus-id="${back}"]`);
      el?.focus();
    }
  }, [selectionStore]);

  const statusText: Record<ConnectionStatus, string> = {
    connecting: "连接中",
    open: "已连接",
    closed: "已断开",
    error: "连接异常",
  };

  return (
    <div className="app">
      <header className="topbar">
        <span className="topbar__brand">AI 研发公司</span>
        <span className="topbar__project">
          项目 <code>{projectId}</code>
          {snapshot && <span className="muted"> · 状态 {snapshot.status}</span>}
        </span>
        <label className="topbar__search">
          检索
          <input type="search" placeholder="任务、角色、房间" aria-label="全局检索" />
        </label>
        <span className="topbar__pending">
          待决 {pendingCount(scene.agents)}
        </span>
        <span
          className={`topbar__status topbar__status--${status}`}
          data-testid="connection-status"
        >
          {statusText[status]}
          {lastUpdate && <span className="muted"> · 更新于 {lastUpdate}</span>}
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
          <button
            type="button"
            className="btn"
            aria-pressed={showList}
            onClick={() => setShowList((v) => !v)}
          >
            {showList ? "隐藏列表视图" : "显示列表视图"}
          </button>
        </nav>

        <main className="center">
          <MapCanvas
            state={pixiState}
            zoom={zoom}
            reduceMotion={reduceMotion}
            selection={selection}
            onSelect={onSelect}
            degraded={asset.degraded}
          />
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
        departmentOf={(id) => DEPARTMENT_BY_ACTOR[id] ?? "未登记部门"}
      />
    </div>
  );
}

/** 待决事项数：阻塞与待复核的角色数。 */
function pendingCount(agents: { state: string }[]): number {
  return agents.filter((a) => a.state === "blocked" || a.state === "review")
    .length;
}
