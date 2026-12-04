// 场景布局计算 —— 纯函数，可脱离渲染层测试。
//
// 03b「尺寸与像素对齐」的规则全落在这里：
//   - 世界坐标以地砖为单位，取整数
//   - 像素坐标 = 格坐标 × TILE_RENDER_PX，始终整数
//   - 精灵锚点在底部中心
//   - 遮挡物按 y 从低到高排序绘制
//
// 渲染层只负责把这些整数坐标交给 PixiJS，因此本层不依赖 Pixi。

import { SPRITE_H, SPRITE_W, TILE_RENDER_PX, type ZoomLevel } from "./palette";
import type { AgentProjection, RoomProjection } from "./types";

export interface Box {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface PlacedAgent {
  agent: AgentProjection;
  /** 精灵左上角像素坐标。 */
  screen: { x: number; y: number };
  /** 脚下的格坐标。 */
  tile: { x: number; y: number };
  /** 状态徽标位置（精灵左上）。 */
  badge: { x: number; y: number };
  /** 平行任务数角标；0 表示不显示。 */
  parallelBadge: { x: number; y: number } | null;
}

export interface PlacedRoom {
  projection: RoomProjection;
  screen: Box;
  /** 房间名牌位置（左上角格）。 */
  label: { x: number; y: number };
}

export interface PlacedLab {
  lab_id: string;
  name: string;
  discipline_code: string;
  availability: "available" | "pending" | "blocked";
  gap_reason: string;
  screen: Box;
  label: { x: number; y: number };
}

/** 地砖矩形 → 像素矩形。缩放档取整数倍，坐标全程整数。 */
export function roomToScreen(
  rect: { x: number; y: number; w: number; h: number },
  zoom: ZoomLevel,
): Box {
  const px = TILE_RENDER_PX[zoom];
  return {
    x: rect.x * px,
    y: rect.y * px,
    width: rect.w * px,
    height: rect.h * px,
  };
}

/** 角色精灵位置。锚点在底部中心：x 居中，y 落在格底边。 */
export function agentToScreen(
  tile: { x: number; y: number },
  zoom: ZoomLevel,
): { x: number; y: number } {
  const px = TILE_RENDER_PX[zoom];
  const spriteW = SPRITE_W * zoom;
  const spriteH = SPRITE_H * zoom;
  return {
    x: tile.x * px + Math.floor((px - spriteW) / 2),
    y: tile.y * px + px - spriteH,
  };
}

/**
 * 摆放全部角色。
 *
 * 同一锚点同一时刻只允许一个角色占用（03b 场景布局约束），
 * 因此冲突时按 agent_id 稳定顺序向后顺延到相邻可驻留格。
 */
export function placeAgents(
  agents: AgentProjection[],
  anchorTiles: Map<string, { x: number; y: number }>,
  zoom: ZoomLevel,
): PlacedAgent[] {
  const used = new Set<string>();
  const out: PlacedAgent[] = [];
  const sorted = [...agents].sort((a, b) => a.agent_id.localeCompare(b.agent_id));
  for (const agent of sorted) {
    const base = anchorTiles.get(agent.anchor_id);
    if (!base) continue;
    let tile = base;
    let guard = 0;
    while (used.has(`${tile.x},${tile.y}`) && guard < 64) {
      tile = { x: tile.x + 1, y: tile.y };
      guard += 1;
    }
    used.add(`${tile.x},${tile.y}`);
    const screen = agentToScreen(tile, zoom);
    const spriteW = SPRITE_W * zoom;
    out.push({
      agent,
      screen,
      tile,
      badge: { x: screen.x + Math.floor((spriteW - 12 * zoom) / 2), y: screen.y - 14 * zoom },
      parallelBadge:
        agent.parallel_count > 0
          ? { x: screen.x + spriteW - 8 * zoom, y: screen.y - 14 * zoom }
          : null,
    });
  }
  return out;
}

/**
 * 绘制顺序：遮挡物按 y 从低到高，角色插在其间。
 *
 * 03b 遮挡规则：完全遮挡的设备上角色改为在相邻可通行格显示定位标记，
 * 保证角色始终可被点击与识别。这里把完全遮挡的格标记出来。
 */
export function paintOrder(
  agents: PlacedAgent[],
  blockers: Array<{ x: number; y: number }>,
): Array<{ kind: "agent" | "blocker"; y: number; index: number }> {
  const items: Array<{ kind: "agent" | "blocker"; y: number; index: number }> = [];
  agents.forEach((a, index) => items.push({ kind: "agent", y: a.tile.y, index }));
  blockers.forEach((b, index) => items.push({ kind: "blocker", y: b.y, index }));
  // y 升序；同 y 时先画家具再画角色，角色站在家具之上。
  return items.sort((a, b) =>
    a.y === b.y
      ? a.kind === b.kind
        ? a.index - b.index
        : a.kind === "blocker"
          ? -1
          : 1
      : a.y - b.y,
  );
}

// ---------- 相机 ----------

export interface CameraState {
  /** 视口左上角在世界像素中的位置。 */
  x: number;
  y: number;
}

export interface WorldSize {
  width: number;
  height: number;
}

/**
 * 相机边界钳制。
 *
 * 相机 x/y 是视口左上角在世界像素中的位置 —— 世界原点渲染在屏幕 x = camera.x 处。
 * 因此视口完整落在世界内的合法区间是 [view - world, 0]：
 *   0 表示视口左上角与世界原点重合（看到世界最左侧），
 *   view - world 表示视口右边缘与世界右边缘重合（看到世界最右侧）。
 * 世界比视口小时无从平移，居中显示。
 */
export function clampCamera(
  cam: CameraState,
  world: WorldSize,
  view: { width: number; height: number },
): CameraState {
  const clampAxis = (value: number, worldSize: number, viewSize: number) => {
    if (worldSize <= viewSize) return (worldSize - viewSize) / 2;
    return Math.min(0, Math.max(viewSize - worldSize, value));
  };
  return {
    x: clampAxis(cam.x, world.width, view.width),
    y: clampAxis(cam.y, world.height, view.height),
  };
}

/**
 * 缩放时保持「指挥台居中偏左」的锚点。
 *
 * 03b 布局规则把总部指挥台放在默认视野中心偏左，缩放时这一点必须保持，
 * 否则切换缩放档会让人失去方位感。锚点固定落在视口的 35% / 45% 处。
 *
 * world 容器平移量为 camera.x，因此世界像素 P 出现在屏幕 camera.x + P 上；
 * 要让它落在视口的 35% 处，相机须取 camera.x = 0.35 * 视宽 - P。
 */
export function anchorForZoom(
  anchor: { x: number; y: number },
  zoom: ZoomLevel,
  world: WorldSize,
  view: { width: number; height: number },
): CameraState {
  const px = TILE_RENDER_PX[zoom];
  const next = {
    x: view.width * 0.35 - (anchor.x + 0.5) * px,
    y: view.height * 0.45 - (anchor.y + 0.5) * px,
  };
  return clampCamera(next, world, view);
}
