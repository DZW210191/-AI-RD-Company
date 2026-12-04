// 03b 视觉基线常量。
//
// 这些数值不是装饰 —— 它们是 03b 的量化指标，由渲染层与测试共同引用。
// 改动任何一项都会改变像素对齐与截图判定，因此集中在此处。
//
// 界面色阶是专业深色控制台：底色为深蓝灰，层级靠明度区分而非靠描边，
// 状态色沿用 03b 的语义取值，保证在深底上对比度足够。

/** 基础地砖边长，像素风基准尺寸。 */
export const TILE_PX = 32;

/** 整数倍缩放档位，仅此三档，禁止非整数缩放。 */
export const ZOOM_LEVELS = [1, 2, 3] as const;
export type ZoomLevel = (typeof ZOOM_LEVELS)[number];

/** 各缩放档下的地砖绘制尺寸，与 TILE_PX 成整数倍。 */
export const TILE_RENDER_PX: Record<ZoomLevel, number> = {
  1: 32,
  2: 64,
  3: 96,
};

/** 角色精灵主体尺寸。 */
export const SPRITE_W = 16;
export const SPRITE_H = 16;

/** 状态徽标尺寸与相对角色的偏移。 */
export const BADGE_PX = 12;
export const BADGE_GAP_PX = 2;

/** 缩放档切换的线性过渡时长（毫秒）。 */
export const ZOOM_TRANSITION_MS = 150;

/** 像素色 —— 地图贴图用。取自 03b「色板」。 */
export const PX = {
  floor: "#3A4757",
  floorAlt: "#44525F",
  corridor: "#4E5D6B",
  wall: "#222B36",
  wallLight: "#33404E",
  desk: "#8A6A45",
  data: "#4A7C8C",
  verify: "#6E8F3F",
  archive: "#7A5C8E",
  pending: "#3A4757",
  meeting: "#9A7B3F",
  labEquip: "#5A6472",
  shadow: "#1A212A",
  outline: "#11161C",
} as const;

/**
 * 界面语义色 —— React 面板与状态徽标用。
 *
 * 深色控制台底色上的取值：底为 #10151D，卡片为 #171E29，边界为 #2A3542。
 * 状态色相对 03b 原值提亮，保证在深底上的可读性。
 */
export const INK = {
  /** 页面底色。 */
  canvas: "#10151D",
  /** 卡片 / 面板底色。 */
  surface: "#171E29",
  /** 次级底色（表头、标签底）。 */
  surfaceAlt: "#1E2734",
  /** 悬停与选中底色。 */
  surfaceHi: "#26313F",
  /** 边界线。 */
  border: "#2A3542",
  /** 强边界（输入框、聚焦环）。 */
  borderStrong: "#3C4B5E",
  /** 正文文字。 */
  text: "#E4EAF2",
  /** 次要文字。 */
  textMuted: "#8FA0B4",
  /** 强调文字。 */
  textDim: "#5E6E82",
  /** 主色 —— 深蓝。 */
  primary: "#4A7FBF",
  /** 主色浅调，用于悬停。 */
  primaryHi: "#6A9BD6",
  /** 辅助强调色 —— 青。 */
  accent: "#3FA6A0",
  /** 状态色。 */
  running: "#3FBF7F",
  queued: "#D9A63C",
  blocked: "#E05B5B",
  review: "#3FA6A0",
  idle: "#8FA0B4",
  offline: "#6C7787",
  pending: "#8FA0B4",
  ok: "#3FBF7F",
  warn: "#D98A3C",
  /** 徽标底色 —— 统一浅底保证深色图标可读。 */
  badgeBg: "#E9EEF4",
} as const;

/**
 * 岗位服装主色（ROLE_TINT）。每个岗位唯一，且另有非颜色识别特征，
 * 灰度下仍可区分（03b「岗位识别」章）。
 */
export const ROLE_TINT = {
  ceo_proxy: "#5A6B80",
  pm: "#214E5A",
  supervisor: "#3E5C76",
  researcher: "#1F7A4D",
  reviewer: "#8A6A1F",
  engineer: "#6B4E8E",
  tool_platform: "#4A7C8C",
  quality: "#A83232",
} as const;

export type RoleKey = keyof typeof ROLE_TINT;

/**
 * 岗位显示名。role_key 是内部稳定标识，界面上一律显示中文岗位名，
 * 标识只作为副信息出现（与 03b「岗位识别」一致）。
 */
export const ROLE_LABEL: Record<RoleKey, string> = {
  ceo_proxy: "CEO 代理",
  pm: "项目经理",
  supervisor: "主管",
  researcher: "研究员",
  reviewer: "独立复核人",
  engineer: "工程师",
  tool_platform: "科研工具与平台",
  quality: "质量审计",
};

/** 岗位标识 → 中文岗位名。未登记的标识原样返回，不吞掉信息。 */
export function roleLabel(roleKey: string): string {
  return ROLE_LABEL[roleKey as RoleKey] ?? roleKey;
}

/** 角色的显示状态。每个状态都有唯一图标形状 + 文字标签。 */
export type AgentState =
  | "idle"
  | "queued"
  | "running"
  | "blocked"
  | "review"
  | "rework"
  | "offline";

/**
 * 状态徽标：图标形状与语义色分离。
 *
 * icon 是唯一形状标识 —— 灰度下靠它区分；color 只作辅助。
 * 这里的字形与 scripts/gen_tiles.py 里烧录的位图形状一一对应
 * （○ 圆、◷ 钟、⚙ 齿轮、! 叹号、⌕ 放大镜、↻ 回转、⛓ 断链）。
 */
export const STATE_BADGE: Record<
  AgentState,
  { icon: string; label: string; color: string }
> = {
  idle: { icon: "○", label: "空闲", color: INK.idle },
  queued: { icon: "◷", label: "排队中", color: INK.queued },
  running: { icon: "⚙", label: "运行中", color: INK.running },
  blocked: { icon: "!", label: "阻塞", color: INK.blocked },
  review: { icon: "⌕", label: "待复核", color: INK.review },
  rework: { icon: "↻", label: "返工", color: INK.blocked },
  offline: { icon: "⛓", label: "失联", color: INK.offline },
};

/** 状态色 → CSS 变量名，供 React 面板引用。 */
export function stateColor(state: AgentState): string {
  return STATE_BADGE[state].color;
}

/**
 * 缩放档位选择：取最接近的整数倍档。
 * 非整数缩放会破坏像素边缘，因此只允许落在三档之内。
 */
export function nearestZoom(scale: number): ZoomLevel {
  let best: ZoomLevel = ZOOM_LEVELS[0];
  let bestDiff = Number.POSITIVE_INFINITY;
  for (const z of ZOOM_LEVELS) {
    const diff = Math.abs(z - scale);
    if (diff < bestDiff) {
      bestDiff = diff;
      best = z;
    }
  }
  return best;
}
