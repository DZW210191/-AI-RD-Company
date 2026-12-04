// 事件流抽屉。
//
// 03「主界面布局」：底部提供事件流抽屉，支持时间、项目、等级和岗位筛选。
// 03「前端交付与验收」：从事件流回到部门和角色 —— 每条事件都给出可点击的
// 主体链接。

import { useMemo, useState } from "react";

import { STATE_BADGE } from "../visual/palette";
import type { AgentProjection } from "../visual/types";

export interface EventItem {
  seq: number;
  type: string;
  actor_id: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface EventDrawerProps {
  events: EventItem[];
  /** 事件涉及的角色，供「回到角色」链接使用。 */
  agents: AgentProjection[];
  onSelectAgent: (agentId: string) => void;
  /** 从事件流跳到任务。 */
  onSelectTask: (taskId: string) => void;
  /** 事件涉及的主体部门（来自 actor 的部门）。 */
  departmentOf: (actorId: string) => string;
}

const LEVELS: Array<{ key: string; label: string; match: (t: string) => boolean }> = [
  { key: "all", label: "全部", match: () => true },
  { key: "block", label: "阻塞与失败", match: (t) => /blocked|failed|timeout/.test(t) },
  { key: "review", label: "复核与签收", match: (t) => /review|sign|verif/.test(t) },
  { key: "run", label: "运行", match: (t) => /^run\./.test(t) },
];

function eventText(ev: EventItem): string {
  const p = ev.payload as Record<string, string | undefined>;
  switch (ev.type) {
    case "task.transitioned":
      return `任务 ${p.task_id ?? "?"}：${p.from ?? "?"} → ${p.to ?? "?"}`;
    case "task.blocked":
      return `任务 ${p.task_id ?? "?"} 被阻塞：${p.reason ?? "未具名原因"}`;
    case "task.assigned":
      return `任务 ${p.task_id ?? "?"} 改派：${p.from_owner ?? "无"} → ${p.to_owner ?? "无"}`;
    case "task.review_requested":
      return `任务 ${p.task_id ?? "?"} 提交复核`;
    case "task.review_failed":
      return `任务 ${p.task_id ?? "?"} 复核未通过`;
    case "task.accepted":
      return `任务 ${p.task_id ?? "?"} 验收通过`;
    case "run.started":
      return `运行 ${p.run_id ?? "?"} 开始`;
    case "run.completed":
      return `运行 ${p.run_id ?? "?"} 完成`;
    case "run.failed":
      return `运行 ${p.run_id ?? "?"} 失败`;
    case "run.timeout":
      return `运行 ${p.run_id ?? "?"} 超时回收`;
    case "scheduler.task_dispatched":
      return `调度派发任务 ${p.task_id ?? "?"} → ${p.agent_id ?? "?"}`;
    case "meeting.started":
      return `会议 ${p.meeting_id ?? "?"} 开始`;
    case "meeting.action_item_confirmed":
      return `会议行动项 ${p.action_item_id ?? "?"} 关联任务 ${p.task_id ?? "?"}`;
    case "release.candidate_created":
      return `发布候选 ${p.release_id ?? "?"} 已冻结`;
    case "release.verification_recorded":
      return `发布 ${p.release_id ?? "?"} 复验记录`;
    case "release.signed_off":
      return `发布 ${p.release_id ?? "?"} 已签收：${p.decision ?? "?"}`;
    case "release.rejected":
      return `发布 ${p.release_id ?? "?"} 被拒收`;
    default:
      return ev.type;
  }
}

/** 事件涉及的任务标识。 */
function eventTaskId(ev: EventItem): string | null {
  const p = ev.payload as Record<string, unknown>;
  const v = p.task_id;
  return typeof v === "string" ? v : null;
}

/** 事件涉及的角色标识。 */
function eventAgentId(ev: EventItem): string | null {
  const p = ev.payload as Record<string, unknown>;
  for (const key of ["agent_id", "to_owner", "from_owner", "owner_id"]) {
    const v = p[key];
    if (typeof v === "string" && v) return v;
  }
  return null;
}

export function EventDrawer({
  events,
  agents,
  onSelectAgent,
  onSelectTask,
  departmentOf,
}: EventDrawerProps) {
  const [level, setLevel] = useState("all");
  const [actor, setActor] = useState("all");
  const [open, setOpen] = useState(false);

  const actors = useMemo(() => {
    const set = new Set(events.map((e) => e.actor_id));
    return ["all", ...[...set].sort()];
  }, [events]);

  const visible = useMemo(() => {
    const rule = LEVELS.find((l) => l.key === level) ?? LEVELS[0]!;
    return events
      .filter((e) => rule.match(e.type))
      .filter((e) => actor === "all" || e.actor_id === actor)
      .slice(0, 100);
  }, [events, level, actor]);

  const agentName = (id: string): string =>
    agents.find((a) => a.agent_id === id)?.display_name ?? id;

  return (
    <section className="drawer" aria-label="事件流">
      <header className="drawer__head">
        <button
          type="button"
          className="btn"
          aria-expanded={open}
          aria-controls="event-list"
          onClick={() => setOpen((v) => !v)}
        >
          {open ? "收起事件流" : `展开事件流（${events.length}）`}
        </button>
        <label>
          等级
          <select value={level} onChange={(e) => setLevel(e.target.value)}>
            {LEVELS.map((l) => (
              <option key={l.key} value={l.key}>
                {l.label}
              </option>
            ))}
          </select>
        </label>
        <label>
          岗位
          <select value={actor} onChange={(e) => setActor(e.target.value)}>
            {actors.map((a) => (
              <option key={a} value={a}>
                {a === "all" ? "全部" : `${agentName(a)}（${a}）`}
              </option>
            ))}
          </select>
        </label>
      </header>
      <div id="event-list" className="drawer__body" hidden={!open}>
        {visible.length === 0 && <p className="muted">当前筛选下没有事件。</p>}
        <ol className="events">
          {visible.map((ev) => {
            const taskId = eventTaskId(ev);
            const agentId = eventAgentId(ev);
            return (
              <li key={ev.seq}>
                <span className="events__seq">#{ev.seq}</span>
                <span className="events__text">{eventText(ev)}</span>
                <span className="events__meta muted">
                  {agentName(ev.actor_id)} · {departmentOf(ev.actor_id)} ·{" "}
                  {ev.created_at}
                </span>
                {taskId && (
                  <button
                    type="button"
                    className="linkish"
                    onClick={() => onSelectTask(taskId)}
                  >
                    打开任务
                  </button>
                )}
                {agentId && (
                  <button
                    type="button"
                    className="linkish"
                    onClick={() => onSelectAgent(agentId)}
                  >
                    回到角色
                  </button>
                )}
              </li>
            );
          })}
        </ol>
      </div>
    </section>
  );
}

export { STATE_BADGE };
