// 地图容器 —— React 侧的 PixiJS 宿主。
//
// 03b「双渲染栈集成契约」：React 面板不得直接操作 Pixi 场景对象，统一通过
// store 事件；本组件只做三件事：初始化场景、把投影结果交给场景、把点击上抛给
// selection store。除此之外不碰 Pixi 内部状态。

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
}

export function MapCanvas({
  state,
  zoom,
  reduceMotion,
  selection,
  onSelect,
  degraded,
}: MapCanvasProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const sceneRef = useRef<PixiScene | null>(null);
  const onSelectRef = useRef(onSelect);
  onSelectRef.current = onSelect;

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
      scene.setState(state);
      scene.setZoom(zoom);
    });

    // 03b「尺寸与像素对齐」：用 ResizeObserver 监听容器，不按窗口 resize 处理。
    const ro = new ResizeObserver(() => {
      scene.syncSize();
    });
    ro.observe(host);

    return () => {
      disposed = true;
      ro.disconnect();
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
      aria-label="像素总部俯视地图。地图内容在右侧列表视图中有等价文本。"
    />
  );
}
