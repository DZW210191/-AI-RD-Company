// PixiJS 渲染层。
//
// 03b「双渲染栈集成契约」的硬规则：
//   - PixiJS 不发起业务查询，不持有后端实体，只读投影后的显示模型。
//   - React 面板不直接操作 Pixi 场景对象，统一通过 store 事件。
//
// 因此本模块对外只暴露几个动作：装载投影、切换缩放档、平移相机、释放场景。
// 选中通过回调上抛，不在渲染层内部维护业务状态。
//
// 渲染分层（自底向上）：
//   ground  地面瓦片（整层 TileSprite 式平铺，逐格 Sprite）
//   fixture 墙体、门、家具、设备
//   actor   角色精灵
//   badge   状态徽标与平行任务角标
//   label   房间名牌与状态文字
//
// 相机：world 容器承载全部内容，相机只改 world 的位置与缩放。

import { Application, Container, Graphics, Sprite, Text, TextStyle } from "pixi.js";

import {
  INK,
  PX,
  ROLE_TINT,
  SPRITE_H,
  SPRITE_W,
  STATE_BADGE,
  TILE_PX,
  TILE_RENDER_PX,
  ZOOM_TRANSITION_MS,
  type ZoomLevel,
} from "./palette";
import {
  SPRITE_ATLAS,
  TILE_ATLAS,
  frameTexture,
  loadAtlases,
} from "./atlas";
import {
  anchorForZoom,
  clampCamera,
  placeAgents,
  roomToScreen,
  type CameraState,
  type PlacedAgent,
} from "./sceneLayout";
import type { AgentProjection, RoomProjection } from "./types";

export interface PixiSceneOptions {
  /** 场景容器。 */
  container: HTMLElement;
  /** 投影变化时调用。 */
  onSelect: (kind: "agent" | "room" | "lab", id: string) => void;
  /** 减少动态偏好：关闭动画与过渡。 */
  reduceMotion: boolean;
  /** 相机变化时调用（平移 / 缩放后）。 */
  onCameraChange?: (cam: CameraState) => void;
}

export interface PixiSceneState {
  zoom: ZoomLevel;
  /** 当前楼层标识。楼层切换时相机据此重新锚定。 */
  floorId: string;
  agents: AgentProjection[];
  rooms: RoomProjection[];
  /** 锚点标识 → 格坐标。 */
  anchorTiles: Map<string, { x: number; y: number }>;
  /** 房间标识 → 格坐标，用于命中测试。 */
  roomTiles: Map<string, { x: number; y: number }>;
  /** 楼层瓦片网格：每行一个字符串，字符为 tile_ids 下标编码。 */
  tilemap: string[];
  /** 瓦片标识表，下标即网格字符编码。 */
  tileIds: string[];
  /** 楼层格数尺寸。 */
  widthTiles: number;
  heightTiles: number;
}

/** 房间名牌的锚定位置（相对房间矩形，单位：格）。 */
const LABEL_INSET = { x: 0.5, y: 0.5 };

export class PixiScene {
  private app: Application | null = null;
  private world = new Container();
  private groundLayer = new Container();
  private fixtureLayer = new Container();
  private actorLayer = new Container();
  private badgeLayer = new Container();
  private labelLayer = new Container();
  private agents: PlacedAgent[] = [];
  private zoom: ZoomLevel = 1;
  private state: PixiSceneState | null = null;
  private options: PixiSceneOptions;
  /** 相机位置（世界像素）。 */
  private camera: CameraState = { x: 0, y: 0 };
  /** 图集是否就绪。 */
  private atlasesLoaded = false;  /** 键盘焦点所在的地图元素序号。 */
  private focusIndex = -1;
  /** 可聚焦元素序列（角色 + 房间）。 */
  private focusables: Array<{ kind: "agent" | "room"; id: string }> = [];
  /** 地图内焦点由谁持有 —— 与 React 面板是两个独立焦点域（03b「焦点管理」）。 */
  private mapHasFocus = false;
  /** 焦点代理层：画布之上的透明按钮，承载 roving tabindex。 */
  private focusLayer: HTMLDivElement | null = null;
  /** 焦点代理按钮，顺序与 focusables 一致。 */
  private focusProxies: HTMLButtonElement[] = [];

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
      // 不用 resizeTo：它按容器 clientHeight 设置画布高度，而画布若在流内
      // 又反过来决定容器高度，形成尺寸反馈循环 —— 每帧 resize 都会清空
      // WebGL 缓冲，表现为画布黑屏。改由 syncSize() 显式同步。
    });
    app.canvas.setAttribute("role", "img");
    app.canvas.setAttribute(
      "aria-label",
      "像素总部俯视地图。地图内容在右侧列表视图中有等价文本。",
    );
    // 画布是位图，不是交互元素；地图内的可聚焦元素是下方的焦点代理层，
    // 由它们承担 roving tabindex，画布自身不进入 Tab 序列。
    app.canvas.setAttribute("tabindex", "-1");
    this.options.container.appendChild(app.canvas);
    this.app = app;
    // 焦点代理层。画布本身是位图，无法承载可聚焦元素；03b「焦点管理」要求
    // 地图内使用 roving tabindex，方向键在角色与房间之间移动焦点。因此在
    // 画布之上叠一层与投影同序的透明按钮，用真实 DOM 承载焦点与无障碍语义。
    this.focusLayer = document.createElement("div");
    this.focusLayer.className = "map__focus";
    this.options.container.appendChild(this.focusLayer);
    this.world.addChild(
      this.groundLayer,
      this.fixtureLayer,
      this.actorLayer,
      this.badgeLayer,
      this.labelLayer,
    );
    app.stage.addChild(this.world);
    this.syncSize();
    await loadAtlases();
    this.atlasesLoaded = true;
    // 图集到位后补画 —— 之前的投影结果在无贴图时无法呈现。
    this.render();
  }

  /**
   * 装载投影结果。
   *
   * init() 是异步的，投影结果可能先于渲染器就绪到达。此时状态仍然记下，
   * 待渲染器就绪后由 render() 补画 —— 否则场景会以空状态永久定格。
   */
  setState(state: PixiSceneState): void {
    const prev = this.state;
    const floorChanged = prev?.floorId !== state.floorId;
    const zoomChanged = prev?.zoom !== state.zoom;
    this.state = state;
    this.zoom = state.zoom;
    this.render();
    // 楼层换了，世界尺寸随之变化；旧相机位置可能已越界，必须重新锚定。
    if (floorChanged) {
      // 换楼层后重新锚定到新楼层，否则会停在上一层的偏移位置。
      this.resetCamera();
      return;
    }
    // 缩放档随状态一起到达时，setZoom 会因档位相同而早退，锚定必须在这里做，
    // 否则切档后画面尺寸变了、视口却停在旧位置。
    if (zoomChanged) {
      const view = this.viewSize();
      const anchor = this.anchorTile();
      if (anchor && view.width > 0) {
        this.camera = anchorForZoom(anchor, state.zoom, this.worldSize(), view);
        this.applyCamera();
        return;
      }
    }
    this.camera = clampCamera(this.camera, this.worldSize(), this.viewSize());
    this.applyCamera();
  }

  /** 切换缩放档。只允许三档整数倍（03b「尺寸与像素对齐」）。 */
  setZoom(zoom: ZoomLevel): void {
    if (this.zoom === zoom) return;
    const prev = this.zoom;
    this.zoom = zoom;
    this.state = this.state ? { ...this.state, zoom } : this.state;
    this.render();
    // 缩放后把指挥台重新对到视野的 35% / 45% 处，保持方位感。
    const view = this.viewSize();
    const world = this.worldSize();
    const anchor = this.anchorTile();
    if (anchor && view.width > 0) {
      this.camera = anchorForZoom(anchor, zoom, world, view);
      this.applyCamera();
    }
    void prev;
  }

  getZoom(): ZoomLevel {
    return this.zoom;
  }

  /** 当前相机位置（世界像素）。 */
  getCamera(): CameraState {
    return { ...this.camera };
  }

  /** 平移相机。dx/dy 为世界像素增量。 */
  panBy(dx: number, dy: number): void {
    const view = this.viewSize();
    const world = this.worldSize();
    this.camera = clampCamera(
      { x: this.camera.x + dx, y: this.camera.y + dy },
      world,
      view,
    );
    this.applyCamera();
  }

  /** 把某个格坐标居中到视野。 */
  centerOn(tile: { x: number; y: number }): void {
    const view = this.viewSize();
    const world = this.worldSize();
    const px = TILE_RENDER_PX[this.zoom];
    // 世界像素 P 出现在屏幕 camera + P 上，故相机取 视口中心 - P。
    this.camera = clampCamera(
      { x: view.width / 2 - (tile.x + 0.5) * px, y: view.height / 2 - (tile.y + 0.5) * px },
      world,
      view,
    );
    this.applyCamera();
  }

  /** 把相机复位到默认视野（指挥台居中偏左）。 */
  resetCamera(): void {
    const view = this.viewSize();
    const world = this.worldSize();
    const anchor = this.anchorTile();
    if (!anchor || view.width <= 0) return;
    this.camera = anchorForZoom(anchor, this.zoom, world, view);
    this.applyCamera();
  }

  /**
   * 容器尺寸变化时同步渲染分辨率。
   * 03b 要求用 ResizeObserver 监听容器，不按窗口 resize 单独处理。
   *
   * 尺寸未变时不调用 renderer.resize()：resize 会清空帧缓冲，
   * 无谓的重复 resize 会让画布反复闪黑。
   */
  syncSize(): void {
    if (!this.app) return;
    const w = this.options.container.clientWidth;
    const h = this.options.container.clientHeight;
    if (w <= 0 || h <= 0) return;
    const r = this.app.renderer;
    if (r.width === w && r.height === h) return;
    r.resize(w, h);
    // 视口变了，相机要重新钳制，否则会露出世界外的空白。
    this.camera = clampCamera(this.camera, this.worldSize(), this.viewSize());
    this.render();
    this.applyCamera();
  }

  /** 释放场景：销毁纹理与渲染器。切换项目时必须调用。 */
  destroy(): void {
    if (!this.app) return;
    this.world.removeChildren();
    this.focusLayer?.remove();
    this.focusLayer = null;
    this.focusProxies = [];
    this.app.destroy(true, { children: true, texture: true });
    this.app = null;
    this.state = null;
    this.agents = [];
  }

  // ---------- 键盘导航 ----------

  /** 地图是否持有键盘焦点。 */
  hasMapFocus(): boolean {
    return this.mapHasFocus;
  }

  setMapFocus(value: boolean): void {
    this.mapHasFocus = value;
  }

  /** 当前焦点元素。 */
  getFocus(): { kind: "agent" | "room"; id: string } | null {
    return this.focusables[this.focusIndex] ?? null;
  }

  /**
   * 方向键移动焦点。
   *
   * 03b「焦点管理」：地图内使用 roving tabindex，方向键在相邻元素间移动，
   * 焦点顺序按空间位置（先按行再按列）确定。
   */
  moveFocus(dx: number, dy: number): void {
    if (this.focusables.length === 0) return;
    if (this.focusIndex < 0) {
      this.focusIndex = 0;
      this.emitFocus();
      return;
    }
    const cur = this.focusPos(this.focusIndex);
    if (!cur) return;
    let best = -1;
    let bestScore = Number.POSITIVE_INFINITY;
    for (let i = 0; i < this.focusables.length; i += 1) {
      if (i === this.focusIndex) continue;
      const p = this.focusPos(i);
      if (!p) continue;
      const ox = p.x - cur.x;
      const oy = p.y - cur.y;
      // 只考虑目标方向的元素：方向键不跨越相反方向。
      if (dx > 0 && ox <= 0) continue;
      if (dx < 0 && ox >= 0) continue;
      if (dy > 0 && oy <= 0) continue;
      if (dy < 0 && oy >= 0) continue;
      // 主方向优先，其次正交距离。
      const along = dx !== 0 ? Math.abs(ox) : Math.abs(oy);
      const cross = dx !== 0 ? Math.abs(oy) : Math.abs(ox);
      const score = along * 10 + cross;
      if (score < bestScore) {
        bestScore = score;
        best = i;
      }
    }
    if (best < 0) return;
    this.focusIndex = best;
    this.emitFocus();
  }

  /** Tab 进入地图时把焦点落到第一个元素。 */
  focusFirst(): void {
    if (this.focusables.length === 0) return;
    this.focusIndex = this.focusIndex < 0 ? 0 : this.focusIndex;
    this.emitFocus();
  }

  /**
   * 把 DOM 焦点交给某个可聚焦元素。
   *
   * 代理按钮是地图内唯一的真实焦点载体；外部（列表视图、检索结果）
   * 选中某个角色或房间时也要把焦点定位到同一 room_id 的代表元素，
   * 因此提供按标识直接定位的入口。
   */
  focusById(kind: "agent" | "room", id: string): void {
    const idx = this.focusables.findIndex(
      (f) => f.kind === kind && f.id === id,
    );
    if (idx < 0) return;
    this.focusIndex = idx;
    this.applyFocusTabIndex();
    this.focusProxies[idx]?.focus();
  }

  private focusPos(index: number): { x: number; y: number } | null {
    const item = this.focusables[index];
    if (!item) return null;
    if (item.kind === "agent") {
      const a = this.agents.find((p) => p.agent.agent_id === item.id);
      return a ? a.tile : null;
    }
    const t = this.state?.roomTiles.get(item.id);
    return t ?? null;
  }

  private emitFocus(): void {
    const item = this.getFocus();
    if (!item) return;
    this.applyFocusTabIndex();
    this.focusProxies[this.focusIndex]?.focus();
    this.options.onSelect(item.kind, item.id);
  }

  // ---------- 内部 ----------

  private viewSize(): { width: number; height: number } {
    if (!this.app) return { width: 0, height: 0 };
    const r = this.app.renderer;
    return { width: r.width / r.resolution, height: r.height / r.resolution };
  }

  private worldSize(): { width: number; height: number } {
    const px = TILE_RENDER_PX[this.zoom];
    const s = this.state;
    return {
      width: (s?.widthTiles ?? 0) * px,
      height: (s?.heightTiles ?? 0) * px,
    };
  }

  /** 默认锚点：指挥台中心（若当前楼层没有指挥台则取房间区中心）。 */
  private anchorTile(): { x: number; y: number } | null {
    const s = this.state;
    if (!s) return null;
    const cmd = s.rooms.find((r) => r.room.zone === "command");
    if (cmd) {
      const rect = cmd.room.rect;
      return { x: rect.x + rect.w / 2, y: rect.y + rect.h / 2 };
    }
    if (s.rooms.length === 0) return null;
    const first = s.rooms[0]!.room.rect;
    return { x: first.x + first.w / 2, y: first.y + first.h / 2 };
  }

  /** 把相机位置写进 world 容器。 */
  private applyCamera(): void {
    this.world.x = Math.round(this.camera.x);
    this.world.y = Math.round(this.camera.y);
    this.applyFocusLayerTransform();
    this.options.onCameraChange?.(this.getCamera());
  }

  /** 重新绘制全部图层。 */
  private render(): void {
    if (!this.app || !this.state) return;
    if (!this.atlasesLoaded) return;
    const { rooms, agents, anchorTiles, tilemap } = this.state;
    const zoom = this.zoom;
    const px = TILE_RENDER_PX[zoom];

    this.groundLayer.removeChildren();
    this.fixtureLayer.removeChildren();
    this.actorLayer.removeChildren();
    this.badgeLayer.removeChildren();
    this.labelLayer.removeChildren();

    // ---- 地面与固定装置 ----
    const tileIds = TILE_ATLAS.tiles;
    const rowCount = tilemap.length;
    for (let ty = 0; ty < rowCount; ty += 1) {
      const row = tilemap[ty]!;
      for (let tx = 0; tx < row.length; tx += 1) {
        const code = row.charCodeAt(tx);
        const idx = code - 97;
        const tileId = this.tileIdAt(idx);
        if (!tileId) continue;
        const entry = tileIds[tileId];
        if (!entry) continue;
        const spr = new Sprite(frameTexture(TILE_ATLAS.image, entry));
        spr.x = tx * px;
        spr.y = ty * px;
        spr.width = px;
        spr.height = px;
        // 地面与墙、门归入地面层；家具与设备另置一层以保证角色在其上。
        if (isFixture(tileId)) {
          this.fixtureLayer.addChild(spr);
        } else {
          this.groundLayer.addChild(spr);
        }
      }
    }

    // ---- 房间高亮框（选中/待办的可见标记） ----
    for (const rp of rooms) {
      if (rp.attention === "none" && !rp.room.lab_id) continue;
      const box = roomToScreen(rp.room.rect, zoom);
      const g = new Graphics();
      const color = rp.attention === "blocked" ? INK.blocked : INK.warn;
      g.rect(box.x, box.y, box.width, box.height).stroke({
        color: Number.parseInt(color.slice(1), 16),
        width: Math.max(1, Math.floor(zoom / 2)),
        alpha: 0.85,
      });
      this.fixtureLayer.addChild(g);
    }

    // ---- 房间名牌 ----
    // 名牌是深色地面上的文字，必须自带深色底板才读得清；文字用浅色。
    for (const rp of rooms) {
      const box = roomToScreen(rp.room.rect, zoom);
      const label = new Text({
        text: rp.room.name,
        style: new TextStyle({
          fontFamily: "微软雅黑, sans-serif",
          fontSize: 9 * zoom,
          fill: INK.text,
        }),
      });
      const padX = 2 * zoom;
      const padY = 1 * zoom;
      label.x = box.x + LABEL_INSET.x * px;
      label.y = box.y + LABEL_INSET.y * px;
      label.eventMode = "none";
      const plate = new Graphics();
      plate
        .roundRect(
          label.x - padX,
          label.y - padY,
          label.width + padX * 2,
          label.height + padY * 2,
          2 * zoom,
        )
        .fill({ color: Number.parseInt(INK.canvas.slice(1), 16), alpha: 0.82 });
      plate.eventMode = "none";
      this.labelLayer.addChild(plate, label);
    }

    // ---- 角色 ----
    this.agents = placeAgents(agents, anchorTiles, zoom);
    this.focusables = [
      ...this.agents.map((p) => ({ kind: "agent" as const, id: p.agent.agent_id })),
      ...rooms.map((r) => ({ kind: "room" as const, id: r.room.room_id })),
    ];
    this.renderFocusLayer();
    for (const placed of this.agents) {
      const entry = SPRITE_ATLAS.sprites[`role_${placed.agent.role_key}`];
      const sprite = entry
        ? new Sprite(frameTexture(SPRITE_ATLAS.image, entry))
        : null;
      const spriteW = 16 * zoom;
      const spriteH = 16 * zoom;
      if (sprite) {
        sprite.x = placed.screen.x;
        sprite.y = placed.screen.y;
        sprite.width = spriteW;
        sprite.height = spriteH;
        sprite.eventMode = "static";
        sprite.cursor = "pointer";
        const agentId = placed.agent.agent_id;
        sprite.on("pointertap", () => this.options.onSelect("agent", agentId));
        this.actorLayer.addChild(sprite);
      } else {
        // 图集缺该岗位时退回色块，保证角色仍然可见可点。
        const g = new Graphics();
        const tint = (ROLE_TINT as Record<string, string>)[placed.agent.role_key] ?? PX.labEquip;
        g.rect(placed.screen.x, placed.screen.y, spriteW, spriteH).fill(
          Number.parseInt(tint.slice(1), 16),
        );
        g.eventMode = "static";
        g.cursor = "pointer";
        const agentId = placed.agent.agent_id;
        g.on("pointertap", () => this.options.onSelect("agent", agentId));
        this.actorLayer.addChild(g);
      }

      // 状态徽标：图标字形唯一，颜色只作辅助（03b「非颜色依赖」）。
      const badge = STATE_BADGE[placed.agent.state];
      const badgeEntry = SPRITE_ATLAS.sprites[`badge_${placed.agent.state}`];
      const badgeSize = 12 * zoom;
      if (badgeEntry) {
        const b = new Sprite(frameTexture(SPRITE_ATLAS.image, badgeEntry));
        b.x = placed.badge.x;
        b.y = placed.badge.y;
        b.width = badgeSize;
        b.height = badgeSize;
        b.eventMode = "none";
        this.badgeLayer.addChild(b);
      }

      // 平行任务数角标
      if (placed.parallelBadge) {
        const g = new Graphics();
        const r = 5 * zoom;
        g.circle(placed.parallelBadge.x + r, placed.parallelBadge.y + r, r).fill({
          color: Number.parseInt(badge.color.slice(1), 16),
        });
        g.circle(placed.parallelBadge.x + r, placed.parallelBadge.y + r, r).stroke({
          color: Number.parseInt(PX.outline.slice(1), 16),
          width: 1,
        });
        const t = new Text({
          text: String(placed.agent.parallel_count),
          style: new TextStyle({
            fontFamily: "微软雅黑, sans-serif",
            fontSize: 7 * zoom,
            fill: INK.surface,
          }),
        });
        t.anchor.set(0.5);
        t.x = placed.parallelBadge.x + r;
        t.y = placed.parallelBadge.y + r;
        t.eventMode = "none";
        this.badgeLayer.addChild(g, t);
      }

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
      tag.y = placed.screen.y + spriteH + 2;
      tag.eventMode = "none";
      this.labelLayer.addChild(tag);
    }
  }

  /**
   * 重建焦点代理层。
   *
   * 画布是位图，屏幕阅读器与键盘都无法直接聚焦其中的角色与房间。
   * 这里按投影结果生成一组透明按钮覆盖在对应位置，承载 roving tabindex：
   * 只有一个按钮 tabindex=0，其余为 -1；方向键移动焦点，Enter/空格选中。
   * 代理按钮是可访问性的等价入口，不参与渲染，也不改变业务状态。
   */
  private renderFocusLayer(): void {
    const layer = this.focusLayer;
    if (!layer) return;
    layer.replaceChildren();
    this.focusProxies = [];
    const zoom = this.zoom;

    for (const item of this.focusables) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "map__focusable";
      btn.tabIndex = -1;
      let label = "";
      let left = 0;
      let top = 0;
      let width = 0;
      let height = 0;
      if (item.kind === "agent") {
        const placed = this.agents.find((p) => p.agent.agent_id === item.id);
        if (!placed) continue;
        const badge = STATE_BADGE[placed.agent.state];
        label = `${placed.agent.display_name} · ${badge.label}`;
        left = placed.screen.x;
        top = placed.screen.y;
        width = SPRITE_W * zoom;
        height = SPRITE_H * zoom;
        btn.dataset.agentFocus = item.id;
        btn.classList.add("map__focusable--agent");
      } else {
        const rp = this.state?.rooms.find((r) => r.room.room_id === item.id);
        if (!rp) continue;
        label = rp.room.name;
        const box = roomToScreen(rp.room.rect, zoom);
        left = box.x;
        top = box.y;
        width = box.width;
        height = box.height;
        btn.dataset.roomFocus = item.id;
        btn.classList.add("map__focusable--room");
      }
      btn.style.left = `${left}px`;
      btn.style.top = `${top}px`;
      btn.style.width = `${Math.max(width, 1)}px`;
      btn.style.height = `${Math.max(height, 1)}px`;
      btn.setAttribute("aria-label", label);
      const kind = item.kind;
      const id = item.id;
      btn.addEventListener("click", () => {
        this.options.onSelect(kind, id);
      });
      btn.addEventListener("focus", () => {
        this.mapHasFocus = true;
        this.options.onSelect(kind, id);
      });
      layer.appendChild(btn);
      this.focusProxies.push(btn);
    }
    this.applyFocusTabIndex();
    this.applyFocusLayerTransform();
  }

  /** roving tabindex：当前焦点项可 Tab 进入，其余项不可。 */
  private applyFocusTabIndex(): void {
    this.focusProxies.forEach((btn, i) => {
      btn.tabIndex = i === this.focusIndex ? 0 : -1;
    });
  }

  /** 代理层跟随相机平移 —— 代理按钮用的是世界坐标。 */
  private applyFocusLayerTransform(): void {
    if (!this.focusLayer) return;
    this.focusLayer.style.transform =
      `translate(${Math.round(this.camera.x)}px, ${Math.round(this.camera.y)}px)`;
  }

  /** 网格字符 → tile_id。 */
  private tileIdAt(index: number): string | null {
    const ids = this.state?.tileIds;
    if (ids && ids[index]) return ids[index];
    return null;
  }
}

/** 是否为固定装置（墙、门、家具、设备）—— 需要画在角色下层之上。 */
function isFixture(tileId: string): boolean {
  return (
    tileId.startsWith("wall_") ||
    tileId.startsWith("door_") ||
    tileId.startsWith("desk_") ||
    tileId.startsWith("table_") ||
    tileId.startsWith("machine_") ||
    tileId === "plant" ||
    tileId === "chair" ||
    tileId === "sign_post"
  );
}

export { ZOOM_TRANSITION_MS, TILE_PX };
