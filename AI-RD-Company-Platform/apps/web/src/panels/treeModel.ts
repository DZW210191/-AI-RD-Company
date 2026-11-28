// 可访问地图视图 —— 层级树列表。
//
// 03b「可访问地图视图」：地图的空间信息必须在列表视图中有等价表达，列表采用
// 层级树结构，与地图格坐标一一对应；房间名与角色名与地图完全一致。
// 列表与地图共享同一选中状态（验收 V05）。

import { STATE_BADGE } from "../visual/palette";
import type {
  AgentProjection,
  LabSlot,
  RoomProjection,
} from "../visual/types";

export interface TreeRoomNode {
  kind: "room";
  room_id: string;
  name: string;
  zone: string;
  occupants: number;
  attention: RoomProjection["attention"];
  summary: string;
  /** 该房间内的角色，按显示名排序。 */
  agents: AgentProjection[];
}

export interface TreeLabNode {
  kind: "lab";
  lab_id: string;
  name: string;
  discipline_code: string;
  availability: LabSlot["availability"];
  gap_reason: string;
  /** 实验室房间标识，用于与地图房间对应。 */
  room_id: string;
}

export interface TreeFloor {
  floor_id: string;
  name: string;
  rooms: TreeRoomNode[];
  labs: TreeLabNode[];
}

/** 状态徽标的文字表达。状态不依赖颜色，灰度下靠图标与文字区分。 */
export function stateText(state: keyof typeof STATE_BADGE): string {
  const badge = STATE_BADGE[state];
  return `${badge.icon} ${badge.label}`;
}

/**
 * 由投影结果构造层级树。
 *
 * 顺序按布局文件中的房间顺序，保持稳定；角色按显示名排序，
 * 与地图上「同一锚点冲突时按 agent_id 稳定顺延」的规则互不干扰。
 */
export function buildTree(
  floorId: string,
  floorName: string,
  roomOrder: string[],
  rooms: RoomProjection[],
  agents: AgentProjection[],
  labs: LabSlot[],
): TreeFloor {
  const roomById = new Map(rooms.map((r) => [r.room.room_id, r]));
  const treeRooms: TreeRoomNode[] = [];
  for (const roomId of roomOrder) {
    const rp = roomById.get(roomId);
    if (!rp) continue;
    if (rp.room.zone === "corridor") continue; // 走廊不承载角色事实
    const inRoom = agents
      .filter((a) => a.room_id === roomId)
      .sort((a, b) => a.display_name.localeCompare(b.display_name, "zh-CN"));
    treeRooms.push({
      kind: "room",
      room_id: roomId,
      name: rp.room.name,
      zone: rp.room.zone,
      occupants: rp.occupants,
      attention: rp.attention,
      summary: rp.summary,
      agents: inRoom,
    });
  }
  const treeLabs: TreeLabNode[] = labs.map((l) => ({
    kind: "lab",
    lab_id: l.lab_id,
    name: l.name,
    discipline_code: l.discipline_code,
    availability: l.availability,
    gap_reason: l.gap_reason,
    room_id: l.anchor_id,
  }));
  return { floor_id: floorId, name: floorName, rooms: treeRooms, labs: treeLabs };
}

/** 房间注意力 → 文字标签。 */
export function attentionText(attention: RoomProjection["attention"]): string {
  switch (attention) {
    case "review":
      return "待复核";
    case "blocked":
      return "有阻塞";
    case "signoff":
      return "待签收";
    default:
      return "";
  }
}

/** 角色在列表中的一行文本。 */
export function agentLine(a: AgentProjection): string {
  const parts = [`${a.display_name}`, stateText(a.state)];
  if (a.parallel_count > 0) parts.push(`并行 ${a.parallel_count}`);
  if (a.primary_task) parts.push(a.primary_task);
  return parts.join(" · ");
}
