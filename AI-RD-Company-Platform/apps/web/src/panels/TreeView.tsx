// 地图的列表等价视图（层级树）。
//
// 03b「可访问地图视图」：层级树的每一级对应地图上的一个区域、房间或角色，
// 房间名与角色名与地图完全一致；待接入能力位在列表中同样出现并显示缺口说明。
// 列表视图与地图共享同一选中状态（验收 V05、V11）。

import { STATE_BADGE } from "../visual/palette";
import type { Selection } from "../visual/selection";
import { agentLine, attentionText, type TreeFloor } from "./treeModel";

export interface TreeViewProps {
  floor: TreeFloor;
  selection: Selection | null;
  onSelect: (kind: "agent" | "room" | "lab", id: string) => void;
}

export function TreeView({ floor, selection, onSelect }: TreeViewProps) {
  return (
    <div className="tree" role="tree" aria-label={`${floor.name} 层级列表`}>
      <p className="tree__title">{floor.name}</p>
      <ul role="group">
        {floor.rooms.map((room) => {
          const att = attentionText(room.attention);
          const selected =
            selection?.kind === "room" && selection.id === room.room_id;
          return (
            <li key={room.room_id} role="treeitem" aria-selected={selected}>
              <button
                type="button"
                className="tree__node"
                data-room-id={room.room_id}
                onClick={() => onSelect("room", room.room_id)}
              >
                <span className="tree__name">{room.name}</span>
                <span className="muted"> · 角色 {room.occupants}</span>
                {att && <span className="state state--att"> · {att}</span>}
              </button>
              {room.agents.length > 0 && (
                <ul role="group" className="tree__children">
                  {room.agents.map((a) => {
                    const badge = STATE_BADGE[a.state];
                    const sel =
                      selection?.kind === "agent" && selection.id === a.agent_id;
                    return (
                      <li key={a.agent_id} role="treeitem" aria-selected={sel}>
                        <button
                          type="button"
                          className="tree__node"
                          data-agent-id={a.agent_id}
                          onClick={() => onSelect("agent", a.agent_id)}
                        >
                          <span style={{ color: badge.color }}>
                            {badge.icon} {badge.label}
                          </span>
                          <span> {agentLine(a)}</span>
                        </button>
                      </li>
                    );
                  })}
                </ul>
              )}
            </li>
          );
        })}
        {floor.labs.map((lab) => {
          const sel = selection?.kind === "lab" && selection.id === lab.lab_id;
          return (
            <li key={lab.lab_id} role="treeitem" aria-selected={sel}>
              <button
                type="button"
                className="tree__node"
                data-lab-id={lab.lab_id}
                onClick={() => onSelect("lab", lab.lab_id)}
              >
                <span className="tree__name">实验台 {lab.name}</span>
                <span className="muted"> · {lab.discipline_code}</span>
                <span className="state">
                  {lab.availability === "available"
                    ? " · 可运行"
                    : " · 待接入"}
                </span>
                {lab.gap_reason && (
                  <span className="muted"> · 缺口：{lab.gap_reason}</span>
                )}
              </button>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
