# -*- coding: utf-8 -*-
"""生成像素总部的图集资源（03b「瓦片清单」「资产命名与发布」）。

产出三件套，全部随地图资源包发布：

- public/tiles/atlas_tiles.png    瓦片图集（地砖、墙、家具、设备、门、装饰）
- public/tiles/atlas_tiles.json   图集索引：tile_id → 贴图坐标
- public/sprites/atlas_sprites.png 角色精灵与状态徽标图集
- public/sprites/atlas_sprites.json 图集索引：sprite_id → 贴图坐标
- public/assets/manifest.json     资源清单：各文件 sha256

图集索引让「贴图变更不需要改代码，只需更新图集与版本」——
前端只按 tile_id 查坐标，不硬编码像素位置。

尺寸严格为 32×32（瓦片）与 16×16（角色）、12×12（徽标），
同一场景内不混用两种瓦片尺寸（03b「瓦片清单」）。

用法：python scripts/gen_tiles.py
"""
from __future__ import annotations

import hashlib
import json
import os

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_PUBLIC = os.path.join(ROOT, "apps", "web", "public")
# 图集索引放在 src/data 供前端直接 import；贴图 PNG 放在 public 供运行时加载。
WEB_DATA = os.path.join(ROOT, "apps", "web", "src", "data")

TILE = 32
SPRITE = 16
BADGE = 12

# ---------- 03b「色板」像素色 ----------
PX = {
    "floor": (0x3A, 0x47, 0x57),
    "floor_alt": (0x44, 0x52, 0x5F),
    "corridor": (0x4E, 0x5D, 0x6B),
    "wall": (0x22, 0x2B, 0x36),
    "wall_light": (0x33, 0x40, 0x4E),
    "desk": (0x8A, 0x6A, 0x45),
    "data": (0x4A, 0x7C, 0x8C),
    "verify": (0x6E, 0x8F, 0x3F),
    "archive": (0x7A, 0x5C, 0x8E),
    "pending": (0x3A, 0x47, 0x57),
    "meeting": (0x9A, 0x7B, 0x3F),
    "lab_equip": (0x5A, 0x64, 0x72),
    "shadow": (0x1A, 0x21, 0x2A),
    "outline": (0x11, 0x16, 0x1C),
}

# 界面语义色，用于精灵与徽标
INK = {
    "surface_alt": (0xF2, 0xF5, 0xF7),
    "surface": (0xFF, 0xFF, 0xFF),
    "primary": (0x24, 0x32, 0x4A),
}

# 岗位服装主色（03b「岗位识别」）
ROLE_TINT = {
    "ceo_proxy": (0x5A, 0x6B, 0x80),
    "pm": (0x21, 0x4E, 0x5A),
    "supervisor": (0x3E, 0x5C, 0x76),
    "researcher": (0x1F, 0x7A, 0x4D),
    "reviewer": (0x8A, 0x6A, 0x1F),
    "engineer": (0x6B, 0x4E, 0x8E),
    "tool_platform": (0x4A, 0x7C, 0x8C),
    "quality": (0xA8, 0x32, 0x32),
}

SKIN = (0xD9, 0xA8, 0x7C)
HAIR = (0x3A, 0x2E, 0x28)


def mix(a, b, t: float) -> tuple[int, int, int]:
    return tuple(int(round(a[i] + (b[i] - a[i]) * t)) for i in range(3))


# ---------- 瓦片绘制 ----------

def _new(size: int = TILE) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def t_floor_void() -> Image.Image:
    """建筑轮廓之外的空白底。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["outline"] + (255,))
    d.point((0, 0), fill=mix(PX["outline"], PX["wall"], 0.6) + (255,))
    d.point((TILE - 1, TILE - 1), fill=mix(PX["outline"], PX["wall"], 0.6) + (255,))
    return img


def t_floor_default() -> Image.Image:
    """通用地面。研究协作区、办公区共用。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["floor"] + (255,))
    # 微弱纹理差异：每 4 像素一个浅点，制造颗粒感而非纯色块
    for y in range(0, TILE, 4):
        for x in range(0, TILE, 4):
            if (x + y) % 8 == 0:
                d.point((x, y), fill=mix(PX["floor"], PX["floor_alt"], 0.8) + (255,))
    return img


def t_floor_corridor() -> Image.Image:
    """走廊地面。带方向性地板纹，用于区分可通行主轴。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["corridor"] + (255,))
    # 方向性地板纹：纵向条带
    for x in range(0, TILE, 8):
        d.rectangle([x, 0, x + 1, TILE - 1], fill=mix(PX["corridor"], PX["wall_light"], 0.55) + (255,))
    for y in range(0, TILE, 16):
        d.rectangle([0, y, TILE - 1, y], fill=mix(PX["corridor"], PX["wall"], 0.45) + (255,))
    return img


def t_floor_lab() -> Image.Image:
    """实验台地面。与地面区分的警示边线。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=mix(PX["floor"], PX["floor_alt"], 0.5) + (255,))
    # 警示边线：沿对角线的短刻痕
    for i in range(0, TILE, 8):
        d.line([(i, TILE - 1), (i + 6, TILE - 7)], fill=mix(PX["verify"], PX["floor"], 0.35) + (255,))
    return img


def t_floor_pending() -> Image.Image:
    """待接入能力位地面。斜纹填充，45 度，间距 4 像素。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["pending"] + (255,))
    step = 4
    for off in range(-TILE, TILE, step):
        d.line([(off, TILE - 1), (off + TILE - 1, 0)],
               fill=mix(PX["pending"], PX["wall_light"], 0.55) + (255,), width=1)
    return img


def t_floor_archive() -> Image.Image:
    """归档室地面。与指挥台同族但色相区分。"""
    img, d = _new()
    base = mix(PX["floor"], PX["archive"], 0.16)
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=base + (255,))
    for y in range(0, TILE, 8):
        d.rectangle([0, y, TILE - 1, y], fill=mix(base, PX["archive"], 0.35) + (255,))
    return img


def t_floor_command() -> Image.Image:
    """指挥台地面。深色方格，强调规整与秩序。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall_light"] + (255,))
    for y in range(0, TILE, 8):
        for x in range(0, TILE, 8):
            if (x + y) % 16 == 0:
                d.rectangle([x, y, x + 7, y + 7], fill=PX["floor"] + (255,))
    d.rectangle([0, 0, TILE - 1, 0], fill=mix(PX["wall_light"], (255, 255, 255), 0.2) + (255,))
    return img


def t_floor_office() -> Image.Image:
    """办公区地面。细密地毯颗粒。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["floor_alt"] + (255,))
    for y in range(1, TILE, 3):
        for x in range(1, TILE, 3):
            d.point((x, y), fill=mix(PX["floor_alt"], PX["floor"], 0.7) + (255,))
    return img


def t_floor_meeting() -> Image.Image:
    """会议区地面。暖色拼接板，区别于办公冷色。"""
    img, d = _new()
    base = mix(PX["floor"], PX["meeting"], 0.18)
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=base + (255,))
    for y in range(0, TILE, 8):
        d.rectangle([0, y, TILE - 1, y], fill=mix(base, PX["meeting"], 0.28) + (255,))
    d.rectangle([15, 0, 16, TILE - 1], fill=mix(base, PX["outline"], 0.35) + (255,))
    return img


def t_wall_top() -> Image.Image:
    """墙体（房间上边界）。有厚度的高光边。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([0, 0, TILE - 1, 3], fill=PX["wall_light"] + (255,))
    d.rectangle([0, TILE - 3, TILE - 1, TILE - 1], fill=PX["outline"] + (255,))
    for x in range(0, TILE, 16):
        d.rectangle([x, 4, x + 7, 4], fill=mix(PX["wall"], PX["wall_light"], 0.4) + (255,))
    return img


def t_wall_side() -> Image.Image:
    """墙体（房间侧边界）。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([0, 0, 2, TILE - 1], fill=PX["wall_light"] + (255,))
    d.rectangle([TILE - 2, 0, TILE - 1, TILE - 1], fill=PX["outline"] + (255,))
    for y in range(0, TILE, 16):
        d.rectangle([3, y, 3, y + 7], fill=mix(PX["wall"], PX["wall_light"], 0.4) + (255,))
    return img


def t_desk_workbench() -> Image.Image:
    """工作台。可停靠角色；角色绘制于桌面上层。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([2, 4, TILE - 3, TILE - 6], fill=PX["desk"] + (255,))
    d.rectangle([2, 4, TILE - 3, 6], fill=mix(PX["desk"], (255, 255, 255), 0.22) + (255,))
    d.rectangle([2, TILE - 7, TILE - 3, TILE - 6], fill=mix(PX["desk"], PX["outline"], 0.5) + (255,))
    # 台面上的显示器与纸件
    d.rectangle([8, 8, 22, 19], fill=PX["lab_equip"] + (255,))
    d.rectangle([9, 9, 21, 17], fill=mix(PX["data"], (255, 255, 255), 0.15) + (255,))
    d.rectangle([25, 10, 29, 21], fill=INK["surface"] + (255,))
    return img


def t_desk_data() -> Image.Image:
    """资料架。档案区主体。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([1, 1, TILE - 2, TILE - 2], fill=mix(PX["data"], PX["wall"], 0.55) + (255,))
    # 竖排书脊：宽度与颜色各异，形成档案感
    palette = [PX["data"], PX["verify"], PX["archive"], PX["meeting"], PX["floor_alt"]]
    x = 3
    i = 0
    while x < TILE - 3:
        w = 2 + (i % 3)
        if x + w > TILE - 3:
            break
        c = palette[i % len(palette)]
        d.rectangle([x, 5, x + w - 1, TILE - 5], fill=c + (255,))
        d.rectangle([x, 5, x + w - 1, 6], fill=mix(c, (255, 255, 255), 0.35) + (255,))
        x += w + 1
        i += 1
    # 上下横板
    d.rectangle([1, 2, TILE - 2, 4], fill=mix(PX["data"], PX["wall_light"], 0.5) + (255,))
    d.rectangle([1, TILE - 4, TILE - 2, TILE - 2], fill=mix(PX["data"], PX["outline"], 0.4) + (255,))
    return img


def t_table_meeting() -> Image.Image:
    """会议桌。长桌 4 格宽，四格首尾相接成完整长桌。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([0, 6, TILE - 1, TILE - 7], fill=PX["meeting"] + (255,))
    d.rectangle([0, 6, TILE - 1, 8], fill=mix(PX["meeting"], (255, 255, 255), 0.24) + (255,))
    d.rectangle([0, TILE - 9, TILE - 1, TILE - 7], fill=mix(PX["meeting"], PX["outline"], 0.5) + (255,))
    # 桌上纸件
    d.rectangle([6, 14, 12, 20], fill=INK["surface"] + (255,))
    d.rectangle([20, 13, 26, 19], fill=mix(INK["surface"], PX["meeting"], 0.15) + (255,))
    return img


def t_machine_verify() -> Image.Image:
    """验证设备。完全遮挡，角色不可在其上绘制。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([2, 3, TILE - 3, TILE - 4], fill=PX["lab_equip"] + (255,))
    d.rectangle([2, 3, TILE - 3, 5], fill=mix(PX["lab_equip"], (255, 255, 255), 0.2) + (255,))
    d.rectangle([5, 8, TILE - 6, 19], fill=mix(PX["verify"], PX["outline"], 0.55) + (255,))
    # 指示灯
    d.rectangle([6, 22, 8, 24], fill=PX["verify"] + (255,))
    d.rectangle([11, 22, 13, 24], fill=mix(PX["verify"], PX["outline"], 0.4) + (255,))
    d.rectangle([2, TILE - 5, TILE - 3, TILE - 3], fill=PX["outline"] + (255,))
    return img


def t_machine_lab() -> Image.Image:
    """实验设备。完全遮挡。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([3, 2, TILE - 4, TILE - 5], fill=PX["lab_equip"] + (255,))
    d.rectangle([3, 2, TILE - 4, 4], fill=mix(PX["lab_equip"], (255, 255, 255), 0.22) + (255,))
    d.rectangle([5, 7, TILE - 6, 16], fill=mix(PX["data"], PX["outline"], 0.5) + (255,))
    d.rectangle([6, 8, TILE - 8, 11], fill=mix(PX["data"], (255, 255, 255), 0.3) + (255,))
    # 顶部仪器管
    d.rectangle([8, 0, 10, 3], fill=PX["floor_alt"] + (255,))
    d.rectangle([19, 0, 21, 3], fill=PX["floor_alt"] + (255,))
    d.rectangle([3, TILE - 6, TILE - 4, TILE - 3], fill=PX["outline"] + (255,))
    return img


def t_door_open() -> Image.Image:
    """门。通行口。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([0, 0, 2, TILE - 1], fill=PX["wall_light"] + (255,))
    d.rectangle([TILE - 3, 0, TILE - 1, TILE - 1], fill=PX["wall_light"] + (255,))
    d.rectangle([3, 4, TILE - 4, TILE - 1], fill=mix(PX["floor"], PX["floor_alt"], 0.5) + (255,))
    d.rectangle([3, 4, TILE - 4, 6], fill=mix(PX["floor"], (255, 255, 255), 0.12) + (255,))
    return img


def t_door_locked() -> Image.Image:
    """受限门。表示该房间当前不可进入。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([0, 0, 2, TILE - 1], fill=PX["wall_light"] + (255,))
    d.rectangle([TILE - 3, 0, TILE - 1, TILE - 1], fill=PX["wall_light"] + (255,))
    d.rectangle([3, 4, TILE - 4, TILE - 1], fill=mix(PX["wall"], PX["outline"], 0.3) + (255,))
    # 锁扣标记
    d.rectangle([TILE // 2 - 3, 12, TILE // 2 + 2, 18], fill=PX["outline"] + (255,))
    d.rectangle([TILE // 2 - 1, 14, TILE // 2 + 1, 16], fill=(0xC8, 0x4A, 0x4A, 255))
    return img


def t_plant() -> Image.Image:
    """装饰物。纯装饰，不承载状态。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    # 花盆
    d.rectangle([10, 20, 22, 30], fill=mix(PX["desk"], PX["outline"], 0.35) + (255,))
    d.rectangle([9, 19, 23, 21], fill=PX["desk"] + (255,))
    # 枝叶
    leaf = mix(PX["verify"], PX["floor"], 0.18)
    d.ellipse([6, 8, 18, 20], fill=leaf + (255,))
    d.ellipse([14, 5, 26, 17], fill=mix(leaf, (255, 255, 255), 0.14) + (255,))
    d.ellipse([10, 12, 17, 19], fill=mix(leaf, PX["outline"], 0.35) + (255,))
    return img


def t_chair() -> Image.Image:
    """办公椅。俯视靠背与坐垫。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    # 靠背（上方）
    d.rectangle([8, 6, 23, 12], fill=mix(PX["lab_equip"], PX["outline"], 0.35) + (255,))
    d.rectangle([9, 7, 22, 8], fill=mix(PX["lab_equip"], (255, 255, 255), 0.18) + (255,))
    # 坐垫
    d.rectangle([9, 13, 22, 21], fill=PX["lab_equip"] + (255,))
    d.rectangle([10, 14, 21, 16], fill=mix(PX["lab_equip"], (255, 255, 255), 0.14) + (255,))
    # 底座与升降柱
    d.rectangle([15, 22, 16, 26], fill=PX["outline"] + (255,))
    d.rectangle([9, 26, 22, 27], fill=PX["outline"] + (255,))
    return img


def t_sign_post() -> Image.Image:
    """指示牌。指示牌文字在列表视图中以文本呈现。"""
    img, d = _new()
    d.rectangle([0, 0, TILE - 1, TILE - 1], fill=PX["wall"] + (255,))
    d.rectangle([14, 16, 17, 30], fill=PX["wall_light"] + (255,))
    d.rectangle([3, 4, 29, 17], fill=PX["wall_light"] + (255,))
    d.rectangle([4, 5, 28, 7], fill=mix(PX["wall_light"], (255, 255, 255), 0.25) + (255,))
    # 牌面指示条
    d.rectangle([6, 9, 22, 11], fill=PX["data"] + (255,))
    d.rectangle([6, 13, 16, 15], fill=mix(PX["wall_light"], PX["outline"], 0.45) + (255,))
    return img


TILES: list[tuple[str, object]] = [
    ("floor_void", t_floor_void),
    ("floor_default", t_floor_default),
    ("floor_corridor", t_floor_corridor),
    ("floor_lab", t_floor_lab),
    ("floor_pending", t_floor_pending),
    ("floor_archive", t_floor_archive),
    ("floor_command", t_floor_command),
    ("floor_office", t_floor_office),
    ("floor_meeting", t_floor_meeting),
    ("wall_top", t_wall_top),
    ("wall_side", t_wall_side),
    ("desk_workbench", t_desk_workbench),
    ("desk_data", t_desk_data),
    ("table_meeting", t_table_meeting),
    ("machine_verify", t_machine_verify),
    ("machine_lab", t_machine_lab),
    ("door_open", t_door_open),
    ("door_locked", t_door_locked),
    ("plant", t_plant),
    ("chair", t_chair),
    ("sign_post", t_sign_post),
]


# ---------- 角色精灵 ----------

def sprite_for(role: str) -> Image.Image:
    """16×16 角色精灵。

    岗位通过服装主色与轮廓细节双重区分；每个岗位至少一个非颜色识别特征
    （领带、文件夹、烧瓶、肩章、帽带、扳手、护目镜、耳麦），
    灰度下仍可区分（03b「岗位识别」）。
    """
    img, d = _new(SPRITE)
    tint = ROLE_TINT[role]
    outline = PX["outline"]

    # 影子
    d.rectangle([4, 15, 11, 15], fill=PX["shadow"] + (160,))
    # 身体（服装主色）
    d.rectangle([4, 8, 11, 14], fill=tint + (255,))
    d.rectangle([4, 8, 11, 8], fill=mix(tint, (255, 255, 255), 0.18) + (255,))
    # 手臂
    d.rectangle([3, 9, 3, 12], fill=mix(tint, outline, 0.35) + (255,))
    d.rectangle([12, 9, 12, 12], fill=mix(tint, outline, 0.35) + (255,))
    # 头
    d.rectangle([5, 2, 10, 7], fill=SKIN + (255,))
    d.rectangle([5, 2, 10, 3], fill=HAIR + (255,))
    d.rectangle([5, 2, 5, 7], fill=mix(HAIR, outline, 0.3) + (255,))
    d.rectangle([10, 2, 10, 7], fill=mix(HAIR, outline, 0.3) + (255,))
    # 眼睛
    d.point((6, 5), fill=outline + (255,))
    d.point((9, 5), fill=outline + (255,))

    # 非颜色识别特征
    if role == "ceo_proxy":            # 领带
        d.rectangle([7, 9, 8, 12], fill=mix(PX["desk"], (255, 255, 255), 0.35) + (255,))
    elif role == "pm":                 # 文件夹
        d.rectangle([2, 9, 5, 12], fill=INK["surface"] + (255,))
        d.rectangle([2, 9, 5, 9], fill=PX["data"] + (255,))
    elif role == "researcher":         # 烧瓶
        d.rectangle([12, 10, 14, 13], fill=mix(PX["data"], (255, 255, 255), 0.5) + (255,))
        d.rectangle([13, 8, 13, 10], fill=mix(PX["data"], (255, 255, 255), 0.5) + (255,))
    elif role == "reviewer":           # 方形肩章
        d.rectangle([4, 8, 6, 9], fill=INK["surface"] + (255,))
        d.rectangle([9, 8, 11, 9], fill=INK["surface"] + (255,))
    elif role == "quality":            # 帽带
        d.rectangle([5, 3, 10, 4], fill=mix(ROLE_TINT["quality"], (255, 255, 255), 0.3) + (255,))
    elif role == "tool_platform":      # 扳手
        d.rectangle([12, 9, 15, 10], fill=PX["floor_alt"] + (255,))
        d.rectangle([14, 7, 15, 9], fill=PX["floor_alt"] + (255,))
    elif role == "engineer":           # 护目镜
        d.rectangle([5, 4, 10, 5], fill=mix(ROLE_TINT["engineer"], (255, 255, 255), 0.55) + (255,))
    elif role == "supervisor":         # 肩章条纹
        d.rectangle([3, 8, 4, 9], fill=mix(PX["desk"], (255, 255, 255), 0.3) + (255,))
        d.rectangle([11, 8, 12, 9], fill=mix(PX["desk"], (255, 255, 255), 0.3) + (255,))

    # 统一描边，保证在任何背景上轮廓清晰
    px = img.load()
    for y in range(SPRITE):
        for x in range(SPRITE):
            if px[x, y][3] != 0:
                continue
            near = False
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < SPRITE and 0 <= ny < SPRITE and px[nx, ny][3] > 0:
                        near = True
                        break
                if near:
                    break
            if near:
                px[x, y] = outline + (255,)
    return img


# ---------- 状态徽标 ----------
# 10×10 位图，'X' 为图标笔画。每个状态形状唯一，灰度下可区分。

BADGE_BITS: dict[str, list[str]] = {
    # 空闲：空心圆
    "idle": [
        "..XXXX....",
        ".X....X...",
        "X......X..",
        "X......X..",
        "X......X..",
        "X......X..",
        "X......X..",
        ".X....X...",
        "..XXXX....",
        "..........",
    ],
    # 排队中：钟面
    "queued": [
        "..XXXX....",
        ".X....X...",
        "X......X..",
        "X......X..",
        "X...XX.X..",
        "X...XX.X..",
        "X......X..",
        "X......X..",
        ".X....X...",
        "..XXXX....",
    ],
    # 运行中：齿轮
    "running": [
        "...XX.....",
        "..XXXX....",
        ".XXXXXX...",
        "XX.XX.XX..",
        "XXXXXXXX..",
        "XX.XX.XX..",
        ".XXXXXX...",
        "..XXXX....",
        "...XX.....",
        "..........",
    ],
    # 阻塞：感叹号
    "blocked": [
        "...XX.....",
        "...XX.....",
        "...XX.....",
        "...XX.....",
        "...XX.....",
        "...XX.....",
        "...XX.....",
        "..........",
        "..XXXX....",
        "..XXXX....",
    ],
    # 待复核：放大镜
    "review": [
        "..XXXX....",
        ".X....X...",
        "X......X..",
        "X......X..",
        "X......X..",
        ".X....X...",
        "..XXXX....",
        "....XX.X..",
        ".....XX...",
        "......XX..",
    ],
    # 返工：回转箭头
    "rework": [
        "....XXXX..",
        "..XX....X.",
        ".X......X.",
        "X.........",
        "X.........",
        ".X......X.",
        "..XXXX..X.",
        ".....XXXX.",
        "..........",
        "..........",
    ],
    # 失联：禁止符号
    "offline": [
        "..XXXX....",
        ".X....X...",
        "X..XX..X..",
        "X.X..X.X..",
        "X..XXXX.X..",
        "X..XXXX.X..",
        "X.X..X.X..",
        "X..XX..X..",
        ".X....X...",
        "..XXXX....",
    ],
}


def badge_for(state: str, color: tuple[int, int, int]) -> Image.Image:
    """12×12 状态徽标。

    底色统一 surface_alt 并带 1 像素 px_outline 描边（03b「状态叠加层」），
    保证在任何背景上可读。图标形状唯一，颜色只作辅助。
    """
    img, d = _new(BADGE)
    d.rectangle([0, 0, BADGE - 1, BADGE - 1], fill=PX["outline"] + (255,))
    d.rectangle([1, 1, BADGE - 2, BADGE - 2], fill=INK["surface_alt"] + (255,))
    bits = BADGE_BITS[state]
    for y, row in enumerate(bits):
        for x, ch in enumerate(row):
            if ch == "X":
                d.point((x + 1, y + 1), fill=color + (255,))
    return img


# ---------- 图集打包 ----------

def pack(items: list[tuple[str, Image.Image]], cols: int) -> tuple[Image.Image, dict]:
    """把若干图元打包成一张图集，返回图集与 tile_id → 坐标索引。

    允许混合尺寸：格子按最大边长分配，索引记录每个图元的实际尺寸，
    前端据此裁剪贴图（精灵 16×16 与徽标 12×12 同处一张图集）。
    """
    if not items:
        raise SystemExit("空图集")
    cell = max(img.size[0] for _, img in items)
    cell = max(cell, max(img.size[1] for _, img in items))
    rows = (len(items) + cols - 1) // cols
    atlas = Image.new("RGBA", (cols * cell, rows * cell), (0, 0, 0, 0))
    index: dict[str, dict] = {}
    for i, (name, img) in enumerate(items):
        cx, cy = i % cols, i // cols
        atlas.paste(img, (cx * cell, cy * cell))
        index[name] = {
            "x": cx * cell, "y": cy * cell,
            "w": img.size[0], "h": img.size[1],
        }
    return atlas, index


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":"),
                            sort_keys=False))


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


def main() -> None:
    # 瓦片图集
    tile_items = [(name, fn()) for name, fn in TILES]
    atlas_t, index_t = pack(tile_items, 8)
    os.makedirs(os.path.join(WEB_PUBLIC, "tiles"), exist_ok=True)
    os.makedirs(WEB_DATA, exist_ok=True)
    p_tiles = os.path.join(WEB_PUBLIC, "tiles", "atlas_tiles.png")
    atlas_t.save(p_tiles)
    tiles_index = {
        "schema_version": 1,
        "image": "/tiles/atlas_tiles.png",
        "tile_size": TILE,
        "count": len(tile_items),
        "tiles": index_t,
    }
    write_json(os.path.join(WEB_PUBLIC, "tiles", "atlas_tiles.json"), tiles_index)
    write_json(os.path.join(WEB_DATA, "atlasTiles.json"), tiles_index)

    # 精灵与徽标图集
    sprite_items: list[tuple[str, Image.Image]] = []
    for role in ROLE_TINT:
        sprite_items.append(("role_" + role, sprite_for(role)))
    badge_colors = {
        "idle": (0x6B, 0x7A, 0x8C),
        "queued": (0x8A, 0x6A, 0x1F),
        "running": (0x1F, 0x7A, 0x4D),
        "blocked": (0xA8, 0x32, 0x32),
        "review": (0x21, 0x4E, 0x5A),
        "rework": (0xA8, 0x32, 0x32),
        "offline": (0x8A, 0x8A, 0x8A),
    }
    for state, c in badge_colors.items():
        sprite_items.append(("badge_" + state, badge_for(state, c)))
    atlas_s, index_s = pack(sprite_items, 8)
    os.makedirs(os.path.join(WEB_PUBLIC, "sprites"), exist_ok=True)
    p_sprites = os.path.join(WEB_PUBLIC, "sprites", "atlas_sprites.png")
    atlas_s.save(p_sprites)
    sprites_index = {
        "schema_version": 1,
        "image": "/sprites/atlas_sprites.png",
        "sprite_size": SPRITE,
        "badge_size": BADGE,
        "sprites": index_s,
    }
    write_json(os.path.join(WEB_PUBLIC, "sprites", "atlas_sprites.json"), sprites_index)
    write_json(os.path.join(WEB_DATA, "atlasSprites.json"), sprites_index)

    # 资源清单
    write_json(os.path.join(WEB_PUBLIC, "assets", "manifest.json"), {
        "schema_version": 1,
        "asset_version": "1.0.0",
        "hash_algorithm": "sha256",
        "files": {
            "tiles/atlas_tiles.png": sha256_of(p_tiles),
            "tiles/atlas_tiles.json": sha256_of(
                os.path.join(WEB_PUBLIC, "tiles", "atlas_tiles.json")),
            "sprites/atlas_sprites.png": sha256_of(p_sprites),
            "sprites/atlas_sprites.json": sha256_of(
                os.path.join(WEB_PUBLIC, "sprites", "atlas_sprites.json")),
        },
        "note": "地图资源包独立发布，不含业务数据、凭据或人员标识。",
    })

    print("瓦片图集:", len(tile_items), "个 ->", p_tiles, atlas_t.size)
    print("精灵图集:", len(sprite_items), "个 ->", p_sprites, atlas_s.size)


if __name__ == "__main__":
    main()
