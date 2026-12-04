// 地图容器 —— React 侧的 PixiJS 宿主。
//
// 03b「双渲染栈集成契约」：React 面板不得直接操作 Pixi 场景对象，统一通过
// store 事件；本组件只做三件事：初始化场景、把投影结果交给场景、把点击上抛给
// selection store。除此之外不碰 Pixi 内部状态。
//
// 相机交互（拖拽平移 / 滚轮缩放 / 方向键移动焦点）都发生在画布上，
// 因为这些是渲染层自己的状态，不进入 React 的重渲染路径。

import { useEffect, useRef } from "react";

import { PixiScene, type PixiSceneState } from "../visual/pixiScene";
import type { Selection } from "../visual/selection";
import type { ZoomLevel } from "../visual/palette";

export interface MapCanvasProps {
  state: PixiSceneState;
  zoom: ZoomLevel;
  reduceMotion: boolean;
  selection: Selection | null;
  onSelect: (kind: "agent" | "room" | "lab", id: string) => void;
  /** 地图资源包校验失败时为 true —— 此时不渲染像素地图，只保留列表视图。 */
  degraded: boolean;
  /** 缩放档变化时通知上层（滚轮缩放走这条路径）。 */
  onZoomChange?: (zoom: ZoomLevel) => void;
}

export function MapCanvas({
  state,
  zoom,
  reduceMotion,
  selection,
  onSelect,
  degraded,
  onZoomChange,
}: MapCanvasProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const sceneRef = useRef<PixiScene | null>(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;
  const onZoomRef = useRef(onZoomChange);
  onZoomRef.current = onZoomChange;
  // 最新投影与缩放。init() 是异步的，等它就绪时要用当时的最新值，
  // 不能用挂载那一刻的闭包快照 —— 否则场景会以空状态定格。
  const stateRef = useRef(state);
  stateRef.current = state;
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;

  useEffect(() => {
    const host = hostRef.current;
    if (!host || degraded) return;
    let disposed = false;
    const scene = new PixiScene({
      container: host,
      reduceMotion,
      onSelect: (kind, id) => onSelectRef.current(kind, id),
    });
    sceneRef.current = scene;
    void scene.init().then(() => {
      if (disposed) {
        scene.destroy();
        return;
      }
      scene.setState(stateRef.current);
      scene.setZoom(zoomRef.current);
      scene.resetCamera();
    }).catch((e: Error) => {
      // 渲染器起不来时不能静默 —— 地图区域会一直空白。
      // 只保留列表视图可用（degraded 由上层处理），这里把错误挂到宿主元素上。
      host.setAttribute("data-pixi-error", e?.message ?? String(e));
      console.error("Pixi 场景初始化失败", e);
    });

    // 03b「尺寸与像素对齐」：用 ResizeObserver 监听容器，不按窗口 resize 处理。
    const ro = new ResizeObserver(() => {
      scene.syncSize();
    });
    ro.observe(host);

    // ---- 拖拽平移 ----
    // 指针按下即进入拖拽；移动超过阈值才算拖拽，避免与点击选中冲突。
    let dragging = false;
    let moved = false;
    let lastX = 0;
    let lastY = 0;

    const onPointerDown = (e: PointerEvent) => {
      if (e.button !== 0) return;
      dragging = true;
      moved = false;
      lastX = e.clientX;
      lastY = e.clientY;
      host.setPointerCapture(e.pointerId);
    };
    const onPointerMove = (e: PointerEvent) => {
      if (!dragging) return;
      const dx = e.clientX - lastX;
      const dy = e.clientY - lastY;
      if (Math.abs(dx) + Math.abs(dy) < 3) return;
      moved = true;
      lastX = e.clientX;
      lastY = e.clientY;
      // 相机量是「视口左上角在世界中的位置」，世界内容画在 camera + P 处。
      // 因此鼠标向左拖（dx 为负）时相机也要向左移（camera.x 减小），
      // 画面内容才会跟着指针走。
      scene.panBy(dx, dy);
    };
    const onPointerUp = (e: PointerEvent) => {
      dragging = false;
      if (host.hasPointerCapture(e.pointerId)) {
        host.releasePointerCapture(e.pointerId);
      }
    };
    // 拖拽后抑制随后的 click，避免平移结束时误触发选中。
    const onClick = (e: MouseEvent) => {
      if (moved) {
        e.stopPropagation();
        e.preventDefault();
        moved = false;
      }
    };

    // ---- 滚轮缩放 ----
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const next = e.deltaY < 0 ? scene.getZoom() + 1 : scene.getZoom() - 1;
      if (next < 1 || next > 3) return;
      onZoomRef.current?.(next as ZoomLevel);
    };

    // ---- 键盘导航 ----
    // 焦点在地图内的焦点代理按钮上时，方向键在角色与房间之间移动焦点。
    // Enter / 空格交给按钮的原生 click 处理，不在这里拦截。
    const onKeyDown = (e: KeyboardEvent) => {
      scene.setMapFocus(true);
      switch (e.key) {
        case "ArrowLeft":
          scene.moveFocus(-1, 0);
          break;
        case "ArrowRight":
          scene.moveFocus(1, 0);
          break;
        case "ArrowUp":
          scene.moveFocus(0, -1);
          break;
        case "ArrowDown":
          scene.moveFocus(0, 1);
          break;
        default:
          return;
      }
      e.preventDefault();
    };
    const onFocus = () => scene.setMapFocus(true);
    const onBlur = () => scene.setMapFocus(false);

    host.addEventListener("pointerdown", onPointerDown);
    host.addEventListener("pointermove", onPointerMove);
    host.addEventListener("pointerup", onPointerUp);
    host.addEventListener("pointercancel", onPointerUp);
    host.addEventListener("click", onClick, true);
    host.addEventListener("wheel", onWheel, { passive: false });
    host.addEventListener("keydown", onKeyDown);
    host.addEventListener("focusin", onFocus);
    host.addEventListener("focusout", onBlur);

    return () => {
      disposed = true;
      ro.disconnect();
      host.removeEventListener("pointerdown", onPointerDown);
      host.removeEventListener("pointermove", onPointerMove);
      host.removeEventListener("pointerup", onPointerUp);
      host.removeEventListener("pointercancel", onPointerUp);
      host.removeEventListener("click", onClick, true);
      host.removeEventListener("wheel", onWheel);
      host.removeEventListener("keydown", onKeyDown);
      host.removeEventListener("focusin", onFocus);
      host.removeEventListener("focusout", onBlur);
      scene.destroy();
      sceneRef.current = null;
    };
    // 场景只在挂载时创建一次；投影与缩放通过下方 effect 更新。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [degraded]);

  useEffect(() => {
    sceneRef.current?.setState(state);
  }, [state]);

  useEffect(() => {
    sceneRef.current?.setZoom(zoom);
  }, [zoom]);

  useEffect(() => {
    if (!selection) return;
    // 选中变化后把焦点交给地图内的等价元素（03b 焦点管理）。
    const host = hostRef.current;
    if (!host) return;
    const scene = sceneRef.current;
    if (scene) {
      scene.focusById(
        selection.kind === "agent" ? "agent" : "room",
        selection.id,
      );
    }
    const el = host.querySelector<HTMLElement>(
      selection.kind === "agent"
        ? `[data-agent-focus="${selection.id}"]`
        : `[data-room-focus="${selection.id}"]`,
    );
    el?.focus();
  }, [selection]);

  if (degraded) {
    return (
      <div className="map map--degraded" role="img" aria-label="地图资源包校验失败，已降级到列表视图">
        <p className="warn">地图资源包哈希校验未通过，已降级为纯列表视图。</p>
      </div>
    );
  }

  return (
    <div
      className="map"
      ref={hostRef}
      data-testid="map-canvas"
      role="group"
      aria-label="像素总部俯视地图。可拖拽平移，滚轮缩放，方向键在角色与房间间移动焦点。地图内容在右侧列表视图中有等价文本。"
    />
  );
}
