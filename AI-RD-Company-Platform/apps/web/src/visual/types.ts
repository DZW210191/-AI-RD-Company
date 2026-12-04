// 场景布局与投影模型的类型。
//
// 布局来自地图资源包（03b「资产命名与发布」章），不含任何业务数据。
// 业务数据来自服务端快照与事件流，两者分离。

/** 区域类型（03b 场景布局 schema 的 zone 枚举）。 */
export type Zone =
  | "command"
  | "lab"
  | "meeting"
  | "archive"
  | "office"
  | "corridor"
  | "pending";

export interface RoomRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

export interface Room {
  room_id: string;
  name: string;
  rect: RoomRect;
  zone: Zone;
  /** true 表示可作为角色驻留或排队落位点。 */
  restable: boolean;
  /** 可同时驻留角色数，0 表示不驻留。 */
  capacity: number;
  /** 能力位房间才带：学科能力位标识。 */
  lab_id?: string;
  /** 能力位房间才带：学科编号。 */
  discipline_code?: string;
  /** 能力位房间才带：可用性。 */
  availability?: "available" | "pending" | "blocked";
  /** 能力位房间才带：缺口说明（非 available 时非空）。 */
  gap_reason?: string;
}

export interface Anchor {
  anchor_id: string;
  room_id: string;
  x: number;
  y: number;
}

export interface Floor {
  floor_id: string;
  name: string;
  tileset_id: string;
  width_tiles: number;
  height_tiles: number;
  rooms: Room[];
  anchors: Anchor[];
  /**
   * 逐格瓦片网格。每行一个字符串，字符按 `tile_ids` 的下标编码
   * （'a' 对应第 0 种瓦片）。缺省表示该楼层没有瓦片地图。
   */
  tilemap?: string[];
}

export interface SceneLayout {
  schema_version: number;
  scene_version: string;
  /** 瓦片标识表，下标即网格字符编码。 */
  tile_ids?: string[];
  floors: Floor[];
}

/** 能力位：十个学科各占一个，仅通信工程为可用。 */
export interface LabSlot {
  lab_id: string;
  name: string;
  discipline_code: string;
  availability: "available" | "pending" | "blocked";
  gap_reason: string;
  anchor_id: string;
}

/**
 * 角色投影 —— 由快照与事件派生，PixiJS 只读它，不含业务判断。
 * 这是「地图投影」层的输出模型。
 */
export interface AgentProjection {
  agent_id: string;
  display_name: string;
  role_key: string;
  state: import("./palette").AgentState;
  /** 所在房间；不在任何房间时为空。 */
  room_id: string;
  /** 所在房间的显示名；不在任何房间时为空。 */
  room_name: string;
  /** 占用锚点；空闲时为空。 */
  anchor_id: string;
  /** 并行任务数。 */
  parallel_count: number;
  /** 所属部门名。 */
  department: string;
  /** 主要任务标题。 */
  primary_task: string;
  /** 任务标识 —— 详情面板据此追溯到原始任务。 */
  task_id: string;
}

/** 房间投影。 */
export interface RoomProjection {
  room: Room;
  /** 驻留角色数。 */
  occupants: number;
  /** 房间内是否有待复核、阻塞或待签收。 */
  attention: "none" | "review" | "blocked" | "signoff";
  /** 房间内的文字摘要，等价于地图上可获得的事实。 */
  summary: string;
}

/** 整个场景的投影结果。 */
export interface SceneProjection {
  scene_version: string;
  agents: AgentProjection[];
  rooms: RoomProjection[];
  labs: LabSlot[];
  /** 快照与事件对齐后的游标。 */
  cursor: string;
  /** 最近一次更新的服务端时间。 */
  updated_at: string;
}
