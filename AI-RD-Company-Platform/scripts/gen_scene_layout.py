# -*- coding: utf-8 -*-
"""生成像素总部的场景布局资源（03b「总部平面布局」「可访问地图视图」）。

布局是纯地图资源，不含任何业务数据。输出两个文件：

- apps/web/src/data/sceneLayout.json  布局本体（rooms / anchors / floors）
- apps/web/src/data/sceneManifest.json 资源清单（scene_version + 布局哈希）

03b「资产命名与发布」要求地图资源包带独立哈希，哈希不匹配时前端降级到
纯列表视图 —— 因此清单里的 sha256 是布局 JSON 的规范化摘要，由本脚本在
写完布局后重算，保证两侧一致。

用法：python scripts/gen_scene_layout.py
"""
from __future__ import annotations

import hashlib
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "apps", "web", "src", "data")

SCENE_VERSION = "1.1.0"

# 瓦片清单。索引即字符编码 —— 布局网格用每格一个字符表示，
# 避免 JSON 里塞几千个对象。
TILE_IDS = [
    "floor_void", "floor_default", "floor_corridor", "floor_lab",
    "floor_pending", "floor_archive", "floor_command", "floor_office",
    "floor_meeting", "wall_top", "wall_side", "desk_workbench", "desk_data",
    "table_meeting", "machine_verify", "machine_lab", "door_open",
    "door_locked", "plant", "chair", "sign_post",
]
TILE_CHAR = {t: chr(ord("a") + i) for i, t in enumerate(TILE_IDS)}

# 区域 → 地面瓦片。走廊是通行主轴，用方向性地板纹区分。
FLOOR_TILE_BY_ZONE = {
    "command": "floor_command",
    "meeting": "floor_meeting",
    "office": "floor_office",
    "lab": "floor_lab",
    "archive": "floor_archive",
    "pending": "floor_pending",
    "corridor": "floor_corridor",
}

# ---------- 总部一层 ----------
# 48 x 32 格。指挥台位于默认视野中心偏左，会议室 / 验证区 / 归档室沿东西主轴
# 排列，形成「指挥 → 验证 → 归档」的视觉动线（03b 布局规则）。

HQ_ROOMS = [
    ("room_cmd", "总部指挥台", 3, 4, 11, 6, "command", True, 4),
    ("room_meet_a", "会议室 A", 18, 4, 7, 6, "meeting", True, 4),
    ("room_meet_b", "会议室 B", 26, 4, 7, 6, "meeting", True, 4),
    ("room_lib", "资料区", 3, 12, 11, 6, "office", True, 6),
    ("room_verify", "验证区", 18, 12, 14, 6, "lab", True, 6),
    ("room_archive", "归档室", 36, 12, 9, 6, "archive", True, 3),
    ("room_collab", "研究协作区", 3, 21, 12, 7, "office", True, 8),
    ("room_release", "交付打包区", 20, 21, 12, 7, "lab", True, 4),
    ("room_lounge", "公告与休息区", 36, 21, 9, 7, "office", True, 6),
]

# 走廊：贯穿东西主轴的通行带，room_id 用 corridor 前缀登记。
HQ_CORRIDORS = [
    ("corridor_main", "主走廊", 0, 10, 48, 2),
    ("corridor_south", "南侧通道", 0, 18, 48, 2),
    ("corridor_spine", "纵向通道", 15, 0, 2, 32),
]


def anchors_for(room_id: str, x: int, y: int, w: int, h: int, n: int) -> list[dict]:
    """在房间内均匀分布 n 个驻留锚点。"""
    out = []
    for i in range(n):
        ax = x + 1 + (w - 2) * (i + 1) // (n + 1)
        ay = y + h - 2
        out.append({"anchor_id": "a_%s_%d" % (room_id.replace("room_", ""), i),
                    "room_id": room_id, "x": ax, "y": ay})
    return out


def hq_floor() -> dict:
    rooms = []
    anchors = []
    for room_id, name, x, y, w, h, zone, restable, cap in HQ_ROOMS:
        rooms.append({"room_id": room_id, "name": name,
                      "rect": {"x": x, "y": y, "w": w, "h": h},
                      "zone": zone, "restable": restable, "capacity": cap})
        anchors.extend(anchors_for(room_id, x, y, w, h, cap))
    for room_id, name, x, y, w, h in HQ_CORRIDORS:
        rooms.append({"room_id": room_id, "name": name,
                      "rect": {"x": x, "y": y, "w": w, "h": h},
                      "zone": "corridor", "restable": False, "capacity": 0})
    return {"floor_id": "hq_f0", "name": "总部一层",
            "tileset_id": "atlas_hq_interior_v1.0",
            "width_tiles": 48, "height_tiles": 32,
            "rooms": rooms, "anchors": anchors}


# ---------- 研究院楼层（同一模板，仅替换区域标签）----------

INSTITUTES = [
    ("inst_chip", "电子与芯片研究院", [
        ("DS-01", "lab_spice_pd", "SPICE 电路仿真", "pending",
         "SPICE 模型库与叠层参数未就位"),
        ("DS-02", "lab_fixed_point_frontend", "定点模型前端", "pending",
         "定点模型的目标器件位宽与缩放方案未指定"),
        ("DS-03", "lab_eda_flow", "EDA 版图流程", "pending",
         "PDK 版本未锁定，工艺角集合未定义"),
    ]),
    ("inst_ai", "信息通信与 AI 研究院", [
        ("DS-04", "lab_retrieval_eval", "检索评测台", "pending",
         "标注集尚未构建，抽取模型未选定"),
        ("DS-05", "lab_ablation", "消融实验台", "pending",
         "数据集许可未确认，算力配额未定"),
        ("DS-06", "lab_comm_sim", "通信仿真实验台", "available", ""),
    ]),
    ("inst_phys", "物理与计算科学研究院", [
        ("DS-07", "lab_fem_solver", "有限元求解台", "pending",
         "具体物理问题尚未选定，求解器未锁定"),
    ]),
    ("inst_chem", "化学与医药研究院", [
        ("DS-08", "lab_mol_property", "性质预测台", "pending",
         "性质预测模型未选定，量化数据许可待核"),
        ("DS-09", "lab_scaffold_split", "骨架拆分台", "pending",
         "数据集许可待核，结构合理性规则未定义"),
        ("DS-10", "lab_evidence_tier", "证据分级台", "pending",
         "临床数据授权未取得，标注规则集未成文"),
    ]),
]

# 研究院通用房间（03b 研究院楼层模板：资料区 / 办公区 / 会议室 / 验证台）
INST_ROOMS = [
    ("office_lib", "资料区", 2, 14, 8, 5, "office", True, 4),
    ("office_desk", "办公区", 12, 14, 8, 5, "office", True, 6),
    ("room_meeting", "会议室", 22, 14, 8, 5, "meeting", True, 4),
    ("lab_verify", "验证台", 32, 14, 10, 5, "lab", True, 4),
]


def institute_floor(inst_id: str, inst_name: str, labs: list[tuple]) -> dict:
    rooms = []
    anchors = []
    for i, (disc, lab_id, lab_name, avail, gap) in enumerate(labs):
        x = 2 + i * 11
        room_id = "room_%s" % lab_id
        zone = "lab" if avail == "available" else "pending"
        rooms.append({"room_id": room_id, "name": lab_name,
                      "rect": {"x": x, "y": 3, "w": 9, "h": 7},
                      "zone": zone, "restable": True, "capacity": 3,
                      "lab_id": lab_id, "discipline_code": disc,
                      "availability": avail, "gap_reason": gap})
        anchors.extend(anchors_for(room_id, x, 3, 9, 7, 3))
    for room_id, name, x, y, w, h, zone, restable, cap in INST_ROOMS:
        rooms.append({"room_id": "%s_%s" % (inst_id, room_id), "name": name,
                      "rect": {"x": x, "y": y, "w": w, "h": h},
                      "zone": zone, "restable": restable, "capacity": cap})
        anchors.extend(anchors_for("%s_%s" % (inst_id, room_id), x, y, w, h, cap))
    rooms.append({"room_id": "%s_corridor" % inst_id, "name": "主走廊",
                  "rect": {"x": 0, "y": 10, "w": 48, "h": 2},
                  "zone": "corridor", "restable": False, "capacity": 0})
    return {"floor_id": "%s_f0" % inst_id, "name": inst_name,
            "tileset_id": "atlas_institute_v1.0",
            "width_tiles": 48, "height_tiles": 24,
            "rooms": rooms, "anchors": anchors}


def build_tilemap(floor: dict) -> list[str]:
    """生成逐格瓦片网格。

    规则：
      1. 先按房间矩形铺区域地面瓦片（走廊最后铺，覆盖其他房间之外的部分）。
      2. 房间上边界铺 wall_top，左右边界铺 wall_side，形成房间轮廓。
      3. 房间朝走廊的一侧留出门口（door_open）。
      4. 按区域规则摆放家具：办公区工作台 + 椅子，会议区长桌 + 椅子，
         验证区验证设备，实验区实验设备，归档区资料架，休息区植物。
      5. 家具不占用角色锚点所在格。
    """
    w = floor["width_tiles"]
    h = floor["height_tiles"]
    grid = [["floor_void"] * w for _ in range(h)]

    rooms = floor["rooms"]
    anchors = {(a["x"], a["y"]) for a in floor["anchors"]}

    def put(x: int, y: int, tile: str) -> None:
        if 0 <= x < w and 0 <= y < h:
            grid[y][x] = tile

    # 1. 区域地面
    for r in rooms:
        zone = r["zone"]
        tile = FLOOR_TILE_BY_ZONE.get(zone, "floor_default")
        rect = r["rect"]
        for y in range(rect["y"], rect["y"] + rect["h"]):
            for x in range(rect["x"], rect["x"] + rect["w"]):
                put(x, y, tile)

    # 2/3. 墙体与门。走廊房间不设墙。
    solid = [r for r in rooms if r["zone"] != "corridor"]
    for r in solid:
        rect = r["rect"]
        x0, y0 = rect["x"], rect["y"]
        rw, rh = rect["w"], rect["h"]
        for x in range(x0, x0 + rw):
            put(x, y0, "wall_top")
            put(x, y0 + rh - 1, "wall_top")
        for y in range(y0 + 1, y0 + rh - 1):
            put(x0, y, "wall_side")
            put(x0 + rw - 1, y, "wall_side")

    # 门口：房间开在横向走廊的一侧。仅横向走廊参与 —— 纵向通道贯穿全图，
    # 若计入会让每个房间的四面墙都判定为「临走廊」。
    h_corridors = [r["rect"] for r in rooms
                   if r["zone"] == "corridor" and r["rect"]["w"] > r["rect"]["h"]]

    def door_cell(rect: dict) -> tuple[int, int] | None:
        """找房间朝横向走廊的一个门口格。"""
        x0, y0 = rect["x"], rect["y"]
        rw, rh = rect["w"], rect["h"]
        best = None
        best_dist = None
        for c in h_corridors:
            cy0, cy1 = c["y"], c["y"] + c["h"]
            # 走廊必须与房间在横向上有交叠，否则不是这一侧的邻接
            if c["x"] + c["w"] <= x0 or c["x"] >= x0 + rw:
                continue
            for cy in range(cy0, cy1):
                # 房间在走廊上方 → 门口开在下边界；反之开在上边界
                if cy < y0:
                    edge, dist = y0, y0 - cy
                elif cy >= y0 + rh:
                    edge, dist = y0 + rh - 1, cy - (y0 + rh - 1)
                else:
                    continue
                if best_dist is None or dist < best_dist:
                    best_dist = dist
                    best = (x0 + rw // 2, edge)
        return best

    for r in solid:
        cell = door_cell(r["rect"])
        if cell:
            put(cell[0], cell[1], "door_open")

    # 4. 家具。避开锚点格与门口格。
    door_cells = set()
    for r in solid:
        rect = r["rect"]
        for x in range(rect["x"], rect["x"] + rect["w"]):
            for y in (rect["y"], rect["y"] + rect["h"] - 1):
                if grid[y][x] == "door_open":
                    door_cells.add((x, y))

    def free(x: int, y: int) -> bool:
        return (x, y) not in anchors and (x, y) not in door_cells

    def furn_row(x0: int, y0: int, w: int, tile: str, step: int = 1) -> None:
        """沿一行摆放家具，每 step 格一个。跳过锚点格与门口格。"""
        for i in range(w):
            if i % step:
                continue
            x = x0 + i
            if not free(x, y0):
                continue
            put(x, y0, tile)

    for r in solid:
        zone = r["zone"]
        rect = r["rect"]
        x0, y0 = rect["x"], rect["y"]
        rw, rh = rect["w"], rect["h"]
        inner_x0, inner_y0 = x0 + 1, y0 + 1
        inner_w, inner_h = rw - 2, rh - 2
        if inner_w <= 0 or inner_h <= 0:
            continue
        if zone == "office":
            # 工作台沿上排摆，椅子在其下一排
            furn_row(inner_x0, inner_y0, inner_w, "desk_workbench")
            for i in range(inner_w):
                if free(inner_x0 + i, inner_y0 + 1):
                    put(inner_x0 + i, inner_y0 + 1, "chair")
        elif zone == "meeting":
            # 会议桌横贯中部，两侧摆椅
            furn_row(inner_x0, inner_y0 + inner_h // 2, inner_w, "table_meeting")
            for i in range(inner_w):
                if free(inner_x0 + i, inner_y0 + inner_h // 2 - 1):
                    put(inner_x0 + i, inner_y0 + inner_h // 2 - 1, "chair")
        elif zone == "lab":
            furn_row(inner_x0, inner_y0, inner_w, "machine_lab", step=2)
            furn_row(inner_x0, inner_y0 + inner_h - 1, inner_w, "machine_verify", step=2)
        elif zone == "archive":
            furn_row(inner_x0, inner_y0, inner_w, "desk_data")
        elif zone == "command":
            furn_row(inner_x0, inner_y0, inner_w, "desk_workbench", step=2)
        elif zone == "pending":
            # 待接入能力位：工位已备但设备未就位，用工作台示意
            furn_row(inner_x0, inner_y0, inner_w, "desk_workbench")
            for i in range(inner_w):
                if free(inner_x0 + i, inner_y0 + 1):
                    put(inner_x0 + i, inner_y0 + 1, "chair")

    # 装饰物：休息区与走廊两端
    for r in solid:
        if r["zone"] != "office":
            continue
        rect = r["rect"]
        x0, y0 = rect["x"], rect["y"]
        rw, rh = rect["w"], rect["h"]
        for pos in ((x0 + 1, y0 + rh - 2), (x0 + rw - 2, y0 + rh - 2)):
            if free(*pos):
                put(pos[0], pos[1], "plant")
        sx, sy = x0 + rw // 2, y0 + rh - 2
        if free(sx, sy):
            put(sx, sy, "sign_post")

    return ["".join(TILE_CHAR[t] for t in row) for row in grid]


def build() -> dict:
    floors = [hq_floor()]
    for inst_id, inst_name, labs in INSTITUTES:
        floors.append(institute_floor(inst_id, inst_name, labs))
    for f in floors:
        f["tilemap"] = build_tilemap(f)
    return {"schema_version": 1, "scene_version": SCENE_VERSION,
            "tile_ids": TILE_IDS, "floors": floors}


def canonical(obj) -> str:
    """与前端 JSON.stringify 等价的紧凑形式（键序保持插入序）。"""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"),
                      sort_keys=False)


def main() -> None:
    os.makedirs(OUT_DIR, exist_ok=True)
    layout = build()
    text = canonical(layout)
    with open(os.path.join(OUT_DIR, "sceneLayout.json"), "w",
              encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    manifest = {
        "schema_version": 1,
        "scene_version": SCENE_VERSION,
        "layout_file": "sceneLayout.json",
        "hash_algorithm": "sha256",
        "sha256": digest,
        "tile_spec": "tile_...[类别]_[名称]_v[主].[次].png",
        "note": "地图资源包独立发布，不含业务数据、凭据或人员标识。",
    }
    with open(os.path.join(OUT_DIR, "sceneManifest.json"), "w",
              encoding="utf-8", newline="\n") as fh:
        fh.write(canonical(manifest))
    print("layout bytes:", len(text.encode("utf-8")))
    print("sha256:", digest)


if __name__ == "__main__":
    main()
