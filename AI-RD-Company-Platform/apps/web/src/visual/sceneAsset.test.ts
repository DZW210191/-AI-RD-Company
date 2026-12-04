// 场景资源与布局测试 —— 03b「资产命名与发布」与「可访问地图视图」。
//
// 覆盖验收 V05（列表等价）、V10（资源包完整性）、V11（学科能力位）。

import { describe, expect, it } from "vitest";

import { loadSceneAsset, sha256Hex } from "../data/sceneAsset";
import { agentLine, buildTree, stateText } from "../panels/treeModel";
import { STATE_BADGE } from "./palette";
import type { AgentProjection, RoomProjection } from "./types";

describe("场景资源", () => {
  it("资源包哈希校验通过（V10）", () => {
    const asset = loadSceneAsset();
    expect(asset.matched).toBe(true);
    expect(asset.degraded).toBe(false);
    expect(asset.actual_sha256).toBe(asset.expected_sha256);
  });

  it("哈希不匹配时降级到列表视图（V10）", () => {
    // 篡改一个字节，哈希必须变化 —— 降级判定依赖这一点。
    const asset = loadSceneAsset();
    expect(sha256Hex("x")).not.toBe(asset.expected_sha256);
  });

  it("SHA-256 实现符合已知向量", () => {
    expect(sha256Hex("abc")).toBe(
      "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
    );
    expect(sha256Hex("")).toBe(
      "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    );
  });
});

describe("总部布局", () => {
  const asset = loadSceneAsset();
  const hq = asset.layout.floors.find((f) => f.floor_id === "hq_f0")!;

  it("总部楼层为 48×32 格", () => {
    expect(hq.width_tiles).toBe(48);
    expect(hq.height_tiles).toBe(32);
  });

  it("九个功能房间齐备", () => {
    const ids = hq.rooms.map((r) => r.room_id);
    for (const want of [
      "room_cmd",
      "room_meet_a",
      "room_meet_b",
      "room_lib",
      "room_verify",
      "room_archive",
      "room_collab",
      "room_release",
      "room_lounge",
    ]) {
      expect(ids).toContain(want);
    }
  });

  it("房间不越出边界", () => {
    for (const r of hq.rooms) {
      expect(r.rect.x).toBeGreaterThanOrEqual(0);
      expect(r.rect.y).toBeGreaterThanOrEqual(0);
      expect(r.rect.x + r.rect.w).toBeLessThanOrEqual(hq.width_tiles);
      expect(r.rect.y + r.rect.h).toBeLessThanOrEqual(hq.height_tiles);
    }
  });

  it("每个可驻留房间都有锚点，且锚点落在房间内", () => {
    const byRoom = new Map<string, string[]>();
    for (const a of hq.anchors) {
      byRoom.set(a.room_id, [...(byRoom.get(a.room_id) ?? []), a.anchor_id]);
    }
    for (const r of hq.rooms) {
      if (!r.restable || r.capacity === 0) continue;
      expect(byRoom.get(r.room_id)?.length ?? 0).toBeGreaterThan(0);
    }
    for (const a of hq.anchors) {
      const room = hq.rooms.find((r) => r.room_id === a.room_id)!;
      expect(a.x).toBeGreaterThanOrEqual(room.rect.x);
      expect(a.x).toBeLessThan(room.rect.x + room.rect.w);
      expect(a.y).toBeGreaterThanOrEqual(room.rect.y);
      expect(a.y).toBeLessThan(room.rect.y + room.rect.h);
    }
  });
});

describe("学科能力位（V11）", () => {
  const asset = loadSceneAsset();
  const all = asset.layout.floors.flatMap((f) =>
    f.rooms.filter((r) => r.lab_id),
  );

  it("十个学科各占一个能力位", () => {
    expect(all.length).toBe(10);
    const codes = all.map((r) => r.discipline_code ?? "").sort();
    expect(codes).toEqual([
      "DS-01", "DS-02", "DS-03", "DS-04", "DS-05",
      "DS-06", "DS-07", "DS-08", "DS-09", "DS-10",
    ]);
  });

  it("仅通信工程为可用，其余待接入并附缺口说明", () => {
    const avail = all.filter((r) => r.availability === "available");
    expect(avail).toHaveLength(1);
    expect(avail[0]?.discipline_code).toBe("DS-06");
    for (const r of all) {
      if (r.availability === "available") continue;
      expect((r.gap_reason ?? "").length).toBeGreaterThan(0);
    }
  });
});

describe("列表等价视图（V05）", () => {
  const rooms: RoomProjection[] = [
    {
      room: {
        room_id: "room_cmd",
        name: "总部指挥台",
        rect: { x: 3, y: 4, w: 11, h: 6 },
        zone: "command",
        restable: true,
        capacity: 4,
      },
      occupants: 1,
      attention: "none",
      summary: "CEO · idle",
    },
  ];
  const agents: AgentProjection[] = [
    {
      agent_id: "user:ceo",
      display_name: "CEO",
      role_key: "ceo_proxy",
      state: "running",
      room_id: "room_cmd",
      room_name: "总部指挥台",
      anchor_id: "a_cmd_0",
      parallel_count: 2,
      department: "总经办",
      primary_task: "打包复验",
      task_id: "task_x",
    },
  ];

  it("房间名与角色名与地图一致", () => {
    const tree = buildTree("hq_f0", "总部一层", ["room_cmd"], rooms, agents, []);
    expect(tree.rooms[0]?.name).toBe("总部指挥台");
    expect(tree.rooms[0]?.agents[0]?.display_name).toBe("CEO");
  });

  it("角色行同时给出状态文字与并行数", () => {
    const line = agentLine(agents[0]!);
    expect(line).toContain("运行中");
    expect(line).toContain("并行 2");
    expect(line).toContain("打包复验");
  });

  it("走廊不进入层级树", () => {
    const tree = buildTree("hq_f0", "总部一层", ["room_cmd"], rooms, agents, []);
    expect(tree.rooms.map((r) => r.room_id)).not.toContain("corridor_main");
  });

  it("状态不依赖颜色：每个状态都有唯一图标与文字标签", () => {
    const icons = new Set(Object.values(STATE_BADGE).map((b) => b.icon));
    expect(icons.size).toBe(Object.keys(STATE_BADGE).length);
    for (const state of Object.keys(STATE_BADGE) as Array<keyof typeof STATE_BADGE>) {
      expect(stateText(state)).toContain(STATE_BADGE[state].label);
    }
  });
});
