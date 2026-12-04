// 像素图集装载 —— 瓦片与角色精灵的贴图坐标索引。
//
// 03b「资产命名与发布」：贴图变更不需要改代码，只需更新图集与索引。
// 前端只按 tile_id / sprite_id 查坐标，不硬编码像素位置。
//
// 采样必须为 NEAREST，否则像素边缘被插值模糊（03b「尺寸与像素对齐」）。

import { Assets, Rectangle, Texture } from "pixi.js";

import atlasSpritesRaw from "../data/atlasSprites.json";
import atlasTilesRaw from "../data/atlasTiles.json";

export interface AtlasEntry {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface TileAtlas {
  image: string;
  tile_size: number;
  tiles: Record<string, AtlasEntry>;
}

export interface SpriteAtlas {
  image: string;
  sprite_size: number;
  badge_size: number;
  sprites: Record<string, AtlasEntry>;
}

export const TILE_ATLAS = atlasTilesRaw as TileAtlas;
export const SPRITE_ATLAS = atlasSpritesRaw as SpriteAtlas;

/** 图集贴图是否已装载。渲染前必须确认，否则贴图取不到会画空白。 */
export async function loadAtlases(): Promise<void> {
  await Promise.all([
    Assets.load<Texture>(TILE_ATLAS.image),
    Assets.load<Texture>(SPRITE_ATLAS.image),
  ]);
}

/** 贴图是否就绪。 */
export function atlasesReady(): boolean {
  return (
    Assets.get(TILE_ATLAS.image) !== undefined &&
    Assets.get(SPRITE_ATLAS.image) !== undefined
  );
}

/**
 * 从图集里裁出一个子矩形。
 *
 * 直接用 Texture 的帧矩形而不新建 Texture，避免图集帧缓存膨胀。
 */
export function frameTexture(atlas: string, entry: AtlasEntry): Texture {
  const base = Assets.get<Texture>(atlas);
  if (!base) throw new Error(`图集未装载：${atlas}`);
  return new Texture({
    source: base.source,
    frame: new Rectangle(entry.x, entry.y, entry.w, entry.h),
  });
}
