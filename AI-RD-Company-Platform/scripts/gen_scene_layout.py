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

SCENE_VERSION = "1.0.0"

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
    ("room_collab", "研究协作区", 3, 21, 13, 7, "office", True, 8),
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


def build() -> dict:
    floors = [hq_floor()]
    for inst_id, inst_name, labs in INSTITUTES:
        floors.append(institute_floor(inst_id, inst_name, labs))
    return {"schema_version": 1, "scene_version": SCENE_VERSION,
            "floors": floors}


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
