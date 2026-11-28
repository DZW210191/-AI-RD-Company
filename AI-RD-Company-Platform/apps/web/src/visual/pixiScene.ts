// PixiJS 渲染层。
//
// 03b「双渲染栈集成契约」的硬规则：
//   - PixiJS 不发起业务查询，不持有后端实体，只读投影后的显示模型。
//   - React 面板不直接操作 Pixi 场景对象，统一通过 store 事件。
//
// 因此本模块对外只暴露三个动作：装载投影、切换缩放档、释放场景。
// 选中通过回调上抛，不在渲染层内部维护业务状态。

import {
  Application,
  Container,
  Graphics,
  Text,
  TextStyle,
} from "pixi.js";

import {
  INK,
  PX,
  ROLE_TINT,
  STATE_BADGE,
  TILE_PX,
  TILE_RENDER_PX,
  ZOOM_TRANSITION_MS,
  type ZoomLevel,
} from "./palette";
import { placeAgents, roomToScreen, type PlacedAgent } from "./sceneLayout";
import type { AgentProjection, RoomProjection } from "./types";

export interface PixiSceneOptions {
  /** 场景容器。 */
  container: HTMLElement;
  /** 投影变化时调用。 */
  onSelect: (kind: "agent" | "room" | "lab", id: string) => void;
  /** 减少动态偏好：关闭动画与过渡。 */
  reduceMotion: boolean;
}

export interface PixiSceneState {
  zoom: ZoomLevel;
  agents: AgentProjection[];
  rooms: RoomProjection[];
  /** 锚点标识 → 格坐标。 */
  anchorTiles: Map<string, { x: number; y: number }>;
  /** 房间标识 → 格坐标，用于命中测试。 */
  roomTiles: Map<string, { x: number; y: number }>;
}

const ZONE_FILL: Record<string, number> = {
  command: 0x222b36,
  lab: 0x33404e,
  meeting: 0x4a3a20,
  archive: 0x3a2c44,
  office: 0x3a4757,
  corridor: 0x4e5d6b,
  pending: 0x3a4757,
};

const ZONE_STROKE: Record<string, number> = {
  command: 0x4e5d6b,
  lab: 0x5a6472,
  meeting: 0x9a7b3f,
  archive: 0x7a5c8e,
  office: 0x44525f,
  corridor: 0x33404e,
  pending: 0x6b7a8c,
};

/** 像素场景。封装 Pixi 应用，只对外暴露渲染相关动作。 */
export class PixiScene {
  private app: Application | null = null;
  private world = new Container();
  private roomLayer = new Container();
  private actorLayer = new Container();
  private labelLayer = new Container();
  private agents: PlacedAgent[] = [];
  private zoom: ZoomLevel = 1;
  private state: PixiSceneState | null = null;
  private options: PixiSceneOptions;

  constructor(options: PixiSceneOptions) {
    this.options = options;
  }

  async init(): Promise<void> {
    const app = new Application();
    await app.init({
      background: PX.floor,
      antialias: false, // 禁止线性插值，保持像素边缘
      resolution: Math.min(globalThis.devicePixelRatio || 1, 2),
      autoDensity: true,
      resizeTo: this.options.container,
    });
    app.canvas.setAttribute("role", "img");
    app.canvas.setAttribute(
      "aria-label",
      "像素总部俯视地图。地图内容在右侧列表视图中有等价文本。",
    );
    this.options.container.appendChild(app.canvas);
    this.app = app;
    this.world.addChild(this.roomLayer, this.actorLayer, this.labelLayer);
    app.stage.addChild(this.world);
  }

  /** 装载投影结果。 */
  setState(state: PixiSceneState): void {
    this.state = state;
    this.zoom = state.zoom;
    this.render();
  }

  /** 切换缩放档。只允许三档整数倍（03b「尺寸与像素对齐」）。 */
  setZoom(zoom: ZoomLevel): void {
    if (this.zoom === zoom) return;
    this.zoom = zoom;
    this.render();
  }

  getZoom(): ZoomLevel {
    return this.zoom;
  }

  /**
   * 容器尺寸变化时同步渲染分辨率。
   * 03b 要求用 ResizeObserver 监听容器，不按窗口 resize 单独处理。
   */
  syncSize(): void {
    if (!this.app) return;
    const w = this.options.container.clientWidth;
    const h = this.options.container.clientHeight;
    if (w > 0 && h > 0) {
      this.app.renderer.resize(w, h);
      this.render();
    }
  }

  /** 释放场景：销毁纹理与渲染器。切换项目时必须调用。 */
  destroy(): void {
    if (!this.app) return;
    this.world.removeChildren();
    this.app.destroy(true, { children: true, texture: true });
    this.app = null;
    this.state = null;
    this.agents = [];
  }

  /** 重新绘制全部图层。 */
  private render(): void {
    if (!this.app || !this.state) return;
    const { rooms, agents, anchorTiles } = this.state;
    const zoom = this.zoom;

    this.roomLayer.removeChildren();
    this.actorLayer.removeChildren();
    this.labelLayer.removeChildren();

    // 房间矩形
    for (const rp of rooms) {
      const g = new Graphics();
      const box = roomToScreen(rp.room.rect, zoom);
      const zone = rp.room.zone;
      g.rect(box.x, box.y, box.width, box.height).fill({
        color: ZONE_FILL[zone] ?? 0x3a4757,
        alpha: 0.9,
      });
      g.rect(box.x, box.y, box.width, box.height).stroke({
        color: ZONE_STROKE[zone] ?? 0x44525f,
        width: 1,
      });
      if (zone === "pending") {
        // 待接入能力位：斜纹底 + 虚线边（03b「总部平面布局」布局规则）
        drawHatching(g, box.x, box.y, box.width, box.height, TILE_RENDER_PX[zoom]);
        drawDashedBorder(g, box, 4, 4);
      }
      g.eventMode = "static";
      g.cursor = "pointer";
      const roomId = rp.room.room_id;
      g.on("pointertap", () => this.options.onSelect("room", roomId));
      this.roomLayer.addChild(g);

      const label = new Text({
        text: rp.room.name,
        style: new TextStyle({
          fontFamily: "微软雅黑, sans-serif",
          fontSize: 9 * zoom,
          fill: INK.surface,
        }),
      });
      label.x = box.x + 4;
      label.y = box.y + 4;
      this.labelLayer.addChild(label);
    }

    // 角色
    this.agents = placeAgents(agents, anchorTiles, zoom);
    for (const placed of this.agents) {
      const g = new Graphics();
      const spriteW = 16 * zoom;
      const spriteH = 16 * zoom;
      const tint = (ROLE_TINT as Record<string, string>)[placed.agent.role_key] ?? PX.labEquip;
      const tintColor = Number.parseInt(tint.slice(1), 16);

      // 脚下阴影（12×4 椭圆）
      g.ellipse(
        placed.screen.x + spriteW / 2,
        placed.screen.y + spriteH,
        6 * zoom,
        2 * zoom,
      ).fill({ color: Number.parseInt(PX.shadow.slice(1), 16), alpha: 0.35 });

      // 主体 + 1 像素描边
      g.rect(placed.screen.x, placed.screen.y, spriteW, spriteH).fill(tintColor);
      g.rect(placed.screen.x, placed.screen.y, spriteW, spriteH).stroke({
        color: Number.parseInt(PX.outline.slice(1), 16),
        width: 1,
      });
      // 非颜色识别特征：肩章形状（复核者用方形标记）
      if (placed.agent.role_key === "reviewer") {
        g.rect(placed.screen.x + 2 * zoom, placed.screen.y + 2 * zoom, 4 * zoom, 2 * zoom)
          .fill({ color: 0xf2f5f7 });
      } else if (placed.agent.role_key === "researcher") {
        g.rect(placed.screen.x + 3 * zoom, placed.screen.y, 6 * zoom, 2 * zoom)
          .fill({ color: 0xf2f5f7 });
      }

      // 状态徽标：图标 + 底色，形状唯一（灰度可区分）
      const badge = STATE_BADGE[placed.agent.state];
      const badgeSize = 12 * zoom;
      g.rect(placed.badge.x, placed.badge.y, badgeSize, badgeSize).fill({
        color: Number.parseInt(INK.surfaceAlt.slice(1), 16),
      });
      g.rect(placed.badge.x, placed.badge.y, badgeSize, badgeSize).stroke({
        color: Number.parseInt(PX.outline.slice(1), 16),
        width: 1,
      });

      // 平行任务数角标
      if (placed.parallelBadge) {
        g.circle(
          placed.parallelBadge.x + 4 * zoom,
          placed.parallelBadge.y + 4 * zoom,
          5 * zoom,
        ).fill({ color: Number.parseInt(badge.color.slice(1), 16) });
      }

      g.eventMode = "static";
      g.cursor = "pointer";
      const agentId = placed.agent.agent_id;
      g.on("pointertap", () => this.options.onSelect("agent", agentId));

      // 状态文字标签：状态不依赖颜色（03b「图标与文字」）
      const tag = new Text({
        text: `${badge.icon} ${badge.label}`,
        style: new TextStyle({
          fontFamily: "微软雅黑, sans-serif",
          fontSize: 8 * zoom,
          fill: badge.color,
        }),
      });
      tag.x = placed.screen.x;
      tag.y = placed.screen.y + 16 * zoom + 2;

      this.actorLayer.addChild(g);
      this.labelLayer.addChild(tag);
    }
  }
}

/** 45 度斜纹填充，间距 4 像素（03b 瓦片清单 floor_pending）。 */
function drawHatching(
  g: Graphics,
  x: number,
  y: number,
  w: number,
  h: number,
  tile: number,
): void {
  const step = Math.max(4, Math.floor(tile / 8));
  for (let offset = -h; offset < w; offset += step) {
    const x1 = x + Math.max(0, offset);
    const y1 = y + Math.max(0, -offset);
    const x2 = x + Math.min(w, offset + h);
    const y2 = y + Math.min(h, h - Math.max(0, offset) + Math.max(0, -offset));
    if (x2 <= x1) continue;
    g.moveTo(x1, y1).lineTo(x2, y2).stroke({ color: 0x6b7a8c, width: 1, alpha: 0.35 });
  }
}

/** 虚线边框。 */
function drawDashedBorder(
  g: Graphics,
  box: { x: number; y: number; width: number; height: number },
  dash: number,
  gap: number,
): void {
  const edges: Array<[number, number, number, number]> = [
    [box.x, box.y, box.width, 0],
    [box.x, box.y + box.height, box.width, 0],
    [box.x, box.y, 0, box.height],
    [box.x + box.width, box.y, 0, box.height],
  ];
  for (const [ex, ey, dx] of edges) {
    const len = dx !== 0 ? box.width : box.height;
    for (let i = 0; i < len; i += dash + gap) {
      const seg = Math.min(dash, len - i);
      if (dx !== 0) {
        g.moveTo(ex + i, ey).lineTo(ex + i + seg, ey);
      } else {
        g.moveTo(ex, ey + i).lineTo(ex, ey + i + seg);
      }
    }
  }
  g.stroke({ color: 0x6b7a8c, width: 1 });
}

export { ZOOM_TRANSITION_MS, TILE_PX };
