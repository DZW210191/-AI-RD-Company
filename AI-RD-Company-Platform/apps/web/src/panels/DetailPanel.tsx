// 右侧信息面板 —— 总览 / 任务 / 会议 / 交付 / 能力位。
//
// 03b「双渲染栈集成契约」：面板数据全部来自业务 API，不从地图投影反推业务详情。
// 面板内的 Tab 序列不进入地图，地图内的 Tab 序列不进入面板 —— 两个独立焦点域
// （03b「焦点管理」）。
//
// 未选中任何对象时展示总览态，而不是留白 —— 界面任何时刻都要有可用信息。

import { useEffect, useMemo, useRef, useState } from "react";

import {
  fetchLabs,
  fetchRunEvidence,
  fetchRun,
  fetchTask,
  fetchTaskRuns,
  fetchTasks,
  type DeliverySummary,
  type EvidenceItem,
  type LabCapability,
  type MeetingSummary,
  type RunDetail,
  type RunSummary,
  type TaskDetail,
  type TaskSummary,
} from "../api/client";
import { STATE_BADGE, roleLabel, type AgentState } from "../visual/palette";
import type { AgentProjection, RoomProjection } from "../visual/types";
import { agentLine, attentionText } from "./treeModel";
import { IntakePanel } from "./IntakePanel";

export type PanelTab = "overview" | "tasks" | "meetings" | "delivery" | "labs" | "intake";

export interface PanelTabDef {
  key: PanelTab;
  label: string;
}

export const PANEL_TABS: PanelTabDef[] = [
  { key: "overview", label: "总览" },
  { key: "tasks", label: "任务" },
  { key: "meetings", label: "会议" },
  { key: "delivery", label: "交付" },
  { key: "labs", label: "能力位" },
  { key: "intake", label: "指令" },
];

export interface DetailPanelProps {
  selection: { kind: "agent" | "room" | "lab"; id: string } | null;
  agent: AgentProjection | null;
  room: RoomProjection | null;
  /** 关闭详情后把焦点还给原元素。 */
  onClose: () => void;
  /** 项目标识 —— 面板据此读取业务数据。 */
  projectId: string | null;
  /** 当前全部角色的投影，供总览统计。 */
  agents: AgentProjection[];
  /** 会议条目。 */
  meetings: MeetingSummary[];
  /** 交付条目。 */
  deliveries: DeliverySummary[];
  /** 活动标签页。 */
  tab: PanelTab;
  onTabChange: (tab: PanelTab) => void;
}

export type { DeliverySummary, MeetingSummary } from "../api/client";

export function DetailPanel({
  selection,
  agent,
  room,
  onClose,
  projectId,
  agents,
  meetings,
  deliveries,
  tab,
  onTabChange,
}: DetailPanelProps) {
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  // 选中对象时自动切到对应标签页；未选中时留在用户选的标签页上。
  const lastSelection = useRef<string>("");
  useEffect(() => {
    const key = selection ? `${selection.kind}:${selection.id}` : "";
    if (key && key !== lastSelection.current && selection) {
      if (selection.kind === "agent") onTabChange("tasks");
      else if (selection.kind === "lab") onTabChange("labs");
      else if (selection.kind === "room") onTabChange("overview");
    }
    lastSelection.current = key;
  }, [selection, onTabChange]);

  useEffect(() => {
    if (selection) headingRef.current?.focus();
  }, [selection, tab]);

  const counts: Record<PanelTab, number> = {
    overview: 0,
    tasks: 0,
    meetings: meetings.length,
    delivery: deliveries.length,
    labs: 0,
    intake: 0,
  };

  return (
    <aside className="panel panel--detail" aria-label="详情面板">
      <PanelHead
        headingRef={headingRef}
        selection={selection}
        agent={agent}
        room={room}
        onClose={onClose}
      />
      <div className="tabs" role="tablist" aria-label="信息分类">
        {PANEL_TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            id={`tab-${t.key}`}
            aria-selected={tab === t.key}
            aria-controls={`tabpanel-${t.key}`}
            className={tab === t.key ? "tab tab--on" : "tab"}
            onClick={() => onTabChange(t.key)}
          >
            {t.label}
            {counts[t.key] > 0 && (
              <span className="tab__count">{counts[t.key]}</span>
            )}
          </button>
        ))}
      </div>

      <div
        role="tabpanel"
        id={`tabpanel-${tab}`}
        aria-labelledby={`tab-${tab}`}
        className="panel__body"
      >
        {tab === "overview" && (
          <OverviewBody agents={agents} room={room} />
        )}
        {tab === "tasks" && (
          <TasksBody selection={selection} agent={agent} projectId={projectId} />
        )}
        {tab === "meetings" && <MeetingsBody meetings={meetings} />}
        {tab === "delivery" && <DeliveryBody deliveries={deliveries} />}
        {tab === "labs" && (
          <LabsBody selection={selection} />
        )}
        {tab === "intake" && <IntakePanel projectId={projectId} />}
      </div>
    </aside>
  );
}

// ---------- 面板头部 ----------

/**
 * 面板头部。选中对象时给出对象标题与状态，并提供关闭按钮；
 * 未选中时给出占位标题，让面板任何时刻都有明确语义。
 */
function PanelHead({
  headingRef,
  selection,
  agent,
  room,
  onClose,
}: {
  headingRef: React.RefObject<HTMLHeadingElement | null>;
  selection: DetailPanelProps["selection"];
  agent: AgentProjection | null;
  room: RoomProjection | null;
  onClose: () => void;
}) {
  if (selection && agent) {
    const badge = STATE_BADGE[agent.state];
    return (
      <header className="panel__head">
        <h2 ref={headingRef} tabIndex={-1}>
          {agent.display_name}
          <span className="state" style={{ color: badge.color }}>
            {badge.icon} {badge.label}
          </span>
        </h2>
        <button type="button" className="btn" onClick={onClose}>
          关闭详情
        </button>
      </header>
    );
  }
  if (selection && room) {
    const att = attentionText(room.attention);
    return (
      <header className="panel__head">
        <h2 ref={headingRef} tabIndex={-1}>
          {room.room.name}
          {att && <span className="state state--att"> · {att}</span>}
        </h2>
        <button type="button" className="btn" onClick={onClose}>
          关闭详情
        </button>
      </header>
    );
  }
  return (
    <header className="panel__head">
      <h2 ref={headingRef} tabIndex={-1}>
        {selection
          ? selection.kind === "lab"
            ? `能力位 ${selection.id}`
            : "选中对象不在当前快照中"
          : "未选中任何对象"}
      </h2>
    </header>
  );
}

// ---------- 总览 ----------

function OverviewBody({
  agents,
  room,
}: {
  agents: AgentProjection[];
  room: RoomProjection | null;
}) {
  const dist = useMemo(() => {
    const counts = new Map<AgentState, number>();
    for (const a of agents) {
      counts.set(a.state, (counts.get(a.state) ?? 0) + 1);
    }
    return counts;
  }, [agents]);

  const total = agents.length;
  const blocked = dist.get("blocked") ?? 0;
  const review = dist.get("review") ?? 0;
  const running = dist.get("running") ?? 0;
  const rework = dist.get("rework") ?? 0;

  // 选中房间时，概览顶部先给工位与在岗人员 —— 点击房间看工位是主要诉求。
  const occupants = room
    ? agents
        .filter((a) => a.room_id === room.room.room_id)
        .sort((a, b) => a.display_name.localeCompare(b.display_name, "zh-CN"))
    : [];

  return (
    <>
      {room && (
        <section>
          <h3>工位与在岗人员</h3>
          <dl className="kv">
            <dt>房间</dt>
            <dd>{room.room.name}</dd>
            <dt>区域</dt>
            <dd>{room.room.zone}</dd>
            <dt>工位容量</dt>
            <dd>
              {room.occupants} / {room.room.capacity}
            </dd>
            {room.room.lab_id && (
              <>
                <dt>能力位</dt>
                <dd>{room.room.lab_id}</dd>
              </>
            )}
          </dl>
          {occupants.length === 0 ? (
            <p className="empty">该房间当前没有在岗人员。</p>
          ) : (
            <ul className="rows">
              {occupants.map((a) => (
                <li key={a.agent_id}>
                  <div className="row">
                    <div className="row__top">
                      <span className="row__title">{a.display_name}</span>
                      <span
                        className="chip"
                        style={{ color: STATE_BADGE[a.state].color }}
                      >
                        {STATE_BADGE[a.state].icon} {STATE_BADGE[a.state].label}
                      </span>
                    </div>
                    <div className="row__meta">
                      <span>{roleLabel(a.role_key)}</span>
                      {a.department && <span>{a.department}</span>}
                      {a.primary_task && <span>{a.primary_task}</span>}
                    </div>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <h3>项目态势</h3>
      <div className="stat-grid">
        <div className="stat">
          <div className="stat__value">{total}</div>
          <div className="stat__label">在岗角色</div>
        </div>
        <div className="stat stat--run">
          <div className="stat__value">{running}</div>
          <div className="stat__label">执行中</div>
        </div>
        <div className="stat stat--warn">
          <div className="stat__value">{review}</div>
          <div className="stat__label">待复核</div>
        </div>
        <div className="stat stat--bad">
          <div className="stat__value">{blocked + rework}</div>
          <div className="stat__label">阻塞与返工</div>
        </div>
      </div>

      <h3>状态分布</h3>
      {total === 0 ? (
        <p className="empty">尚无角色落位。</p>
      ) : (
        <>
          <div className="bar" role="img" aria-label="角色状态分布">
            {(["running", "queued", "review", "rework", "blocked", "idle", "offline"] as AgentState[])
              .filter((s) => (dist.get(s) ?? 0) > 0)
              .map((s) => (
                <div
                  key={s}
                  className="bar__seg"
                  style={{
                    width: `${((dist.get(s) ?? 0) / total) * 100}%`,
                    background: STATE_BADGE[s].color,
                  }}
                />
              ))}
          </div>
          <div className="legend">
            {(["running", "queued", "review", "rework", "blocked", "idle", "offline"] as AgentState[])
              .filter((s) => (dist.get(s) ?? 0) > 0)
              .map((s) => (
                <span key={s} className="legend__item">
                  <span
                    className="legend__dot"
                    style={{ background: STATE_BADGE[s].color }}
                  />
                  {STATE_BADGE[s].icon} {STATE_BADGE[s].label} {dist.get(s)}
                </span>
              ))}
          </div>
        </>
      )}

      <h3>在岗角色</h3>
      {agents.length === 0 ? (
        <p className="empty">当前没有角色在岗。</p>
      ) : (
        <ul className="rows">
          {agents.map((a) => (
            <li key={a.agent_id}>
              <div className="row">
                <div className="row__top">
                  <span className="row__title">{a.display_name}</span>
                  <span
                    className="chip"
                    style={{ color: STATE_BADGE[a.state].color }}
                  >
                    {STATE_BADGE[a.state].icon} {STATE_BADGE[a.state].label}
                  </span>
                </div>
                <div className="row__meta">
                  <span>{roleLabel(a.role_key)}</span>
                  {a.room_name && <span>{a.room_name}</span>}
                  {a.parallel_count > 0 && (
                    <span>并行 {a.parallel_count}</span>
                  )}
                </div>
              </div>
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

// ---------- 任务 ----------

function TasksBody({
  selection,
  agent,
  projectId,
}: {
  selection: DetailPanelProps["selection"];
  agent: AgentProjection | null;
  projectId: string | null;
}) {
  const [tasks, setTasks] = useState<TaskSummary[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!projectId) return;
    let alive = true;
    fetchTasks(projectId)
      .then((r) => {
        if (alive) setTasks(r.items);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, [projectId]);

  if (agent) {
    return (
      <>
        <AgentBody agent={agent} />
      </>
    );
  }

  return (
    <>
      <h3>任务清单</h3>
      {error && <p className="error">任务读取失败：{error}</p>}
      {tasks.length === 0 && !error && (
        <p className="empty">当前项目没有任务。</p>
      )}
      <ul className="rows">
        {tasks.map((t) => (
          <li key={t.task_id}>
            <div className="row">
              <div className="row__top">
                <span className="row__title">{t.title || t.key}</span>
                <span className={statusChipClass(t.status)}>{t.status}</span>
              </div>
              <div className="row__meta">
                <span>{t.key}</span>
                {t.owner_id && <span>{t.owner_id}</span>}
                {t.blocked_reason && (
                  <span className="warn">{t.blocked_reason}</span>
                )}
              </div>
            </div>
          </li>
        ))}
      </ul>
      {selection?.kind === "agent" && !agent && (
        <p className="muted">角色 {selection.id} 已不在当前快照中。</p>
      )}
    </>
  );
}

function AgentBody({ agent }: { agent: AgentProjection }) {
  const [task, setTask] = useState<TaskDetail | null>(null);
  const [runs, setRuns] = useState<RunSummary[]>([]);
  const [activeRun, setActiveRun] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setTask(null);
    setRuns([]);
    setActiveRun(null);
    setError(null);
    // 在册但手上没活的成员没有 task_id —— 不发请求，否则拼出 /tasks//runs
    // 这种空路径请求，必然 404，还要在面板上显示一条无意义的报错。
    if (!agent.task_id) {
      return () => {
        alive = false;
      };
    }
    fetchTask(agent.task_id)
      .then((t) => {
        if (alive) setTask(t);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      });
    fetchTaskRuns(agent.task_id)
      .then((r) => {
        if (alive) setRuns(r.items);
      })
      .catch(() => {
        /* 运行列表缺失不阻塞主信息 */
      });
    return () => {
      alive = false;
    };
  }, [agent.task_id]);
  return (
    <>
      <dl className="kv">
        <dt>岗位</dt>
        <dd>{roleLabel(agent.role_key)}</dd>
        {agent.department && (
          <>
            <dt>部门</dt>
            <dd>{agent.department}</dd>
          </>
        )}
        <dt>所在房间</dt>
        <dd>{agent.room_name || agent.room_id || "—"}</dd>
        <dt>并行任务</dt>
        <dd>{agent.parallel_count}</dd>
        <dt>主要任务</dt>
        <dd>
          {agent.primary_task || "—"}
          {agent.task_id && (
            <>
              <br />
              <code className="muted">{agent.task_id}</code>
            </>
          )}
        </dd>
      </dl>
      {error && <p className="error">任务详情读取失败：{error}</p>}
      {task && (
        <section>
          <h3>原始任务</h3>
          <dl className="kv">
            <dt>标题</dt>
            <dd>{task.title}</dd>
            <dt>状态</dt>
            <dd>{task.status}</dd>
            <dt>承担验收项</dt>
            <dd>{task.criterion_ids.join("、") || "—"}</dd>
            {task.blocked_reason && (
              <>
                <dt>阻塞原因</dt>
                <dd>{task.blocked_reason}</dd>
              </>
            )}
          </dl>
        </section>
      )}
      <section>
        <h3>运行记录</h3>
        {runs.length === 0 && <p className="muted">暂无运行记录。</p>}
        <ul className="runs">
          {runs.map((r) => (
            <li key={r.run_id}>
              <button
                type="button"
                className="linkish"
                data-run-id={r.run_id}
                onClick={() => setActiveRun(r.run_id)}
              >
                {r.run_id}
              </button>
              <span className="muted">
                {" "}
                · {r.status}
                {r.exit_code === null ? "" : ` · 退出码 ${r.exit_code}`}
              </span>
            </li>
          ))}
        </ul>
      </section>
      {activeRun && <RunBody runId={activeRun} />}
    </>
  );
}

/** 运行详情与证据。任务 → 运行 → 证据的追溯链。 */
function RunBody({ runId }: { runId: string }) {
  const [run, setRun] = useState<RunDetail | null>(null);
  const [evidence, setEvidence] = useState<EvidenceItem[]>([]);
  const [partial, setPartial] = useState<EvidenceItem[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setRun(null);
    setEvidence([]);
    setPartial([]);
    setError(null);
    fetchRun(runId)
      .then((r) => {
        if (alive) setRun(r);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      });
    fetchRunEvidence(runId)
      .then((r) => {
        if (!alive) return;
        setEvidence(r.items);
        setPartial(r.partial ?? []);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, [runId]);

  return (
    <section className="runbody">
      <h3>运行 {runId}</h3>
      {error && <p className="error">{error}</p>}
      {run && (
        <dl className="kv">
          <dt>工具</dt>
          <dd>
            {run.tool_id} · {run.tool_version}
          </dd>
          <dt>状态</dt>
          <dd>
            {run.status}
            {run.exit_code === null ? "" : ` · 退出码 ${run.exit_code}`}
          </dd>
          {run.failure_reason && (
            <>
              <dt>失败原因</dt>
              <dd>{run.failure_reason}</dd>
            </>
          )}
          <dt>复现绑定</dt>
          <dd>
            <code className="muted">
              {run.repro_binding
                ? Object.entries(run.repro_binding)
                    .map(([k, v]) => `${k}=${String(v)}`)
                    .join(" · ")
                : "—"}
            </code>
          </dd>
        </dl>
      )}
      <h3>证据</h3>
      {evidence.length === 0 && <p className="muted">尚无证据登记。</p>}
      <ul className="evidence">
        {evidence.map((e) => (
          <li key={e.evidence_id}>
            <span>{e.kind}</span>
            <code className="muted"> {e.digest}</code>
            <span className="muted"> · {e.registered_at}</span>
          </li>
        ))}
      </ul>
      {partial.length > 0 && (
        <p className="warn">
          部分可用证据 {partial.length} 项（超时回队，不可作为有效证据引用）。
        </p>
      )}
    </section>
  );
}

// ---------- 会议 ----------

function MeetingsBody({ meetings }: { meetings: MeetingSummary[] }) {
  if (meetings.length === 0) {
    return (
      <>
        <h3>会议</h3>
        <p className="empty">当前没有会议记录。</p>
      </>
    );
  }
  return (
    <>
      <h3>会议</h3>
      <ul className="rows">
        {meetings.map((m) => (
          <li key={m.meeting_id}>
            <div className="row">
              <div className="row__top">
                <span className="row__title">{m.title || m.meeting_id}</span>
                <span className={statusChipClass(m.status)}>{m.status}</span>
              </div>
              <div className="row__meta">
                <span>第 {m.round_no} 轮</span>
                <span>{m.meeting_id}</span>
                <span>{m.occurred_at.slice(0, 10)}</span>
              </div>
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

// ---------- 交付 ----------

function DeliveryBody({ deliveries }: { deliveries: DeliverySummary[] }) {
  if (deliveries.length === 0) {
    return (
      <>
        <h3>交付</h3>
        <p className="empty">尚未产生交付包。</p>
      </>
    );
  }
  return (
    <>
      <h3>交付</h3>
      <ul className="rows">
        {deliveries.map((d) => (
          <li key={d.release_id}>
            <div className="row">
              <div className="row__top">
                <span className="row__title">{d.version || d.release_id}</span>
                <span className={statusChipClass(d.status)}>{d.status}</span>
              </div>
              <div className="row__meta">
                <span>{d.release_id}</span>
                <span>{d.occurred_at.slice(0, 10)}</span>
              </div>
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

// ---------- 能力位 ----------

function LabsBody({
  selection,
}: {
  selection: DetailPanelProps["selection"];
}) {
  const [labs, setLabs] = useState<LabCapability[]>([]);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    fetchLabs()
      .then((r) => {
        if (alive) setLabs(r.items);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, []);

  const selected = selection?.kind === "lab" ? selection.id : null;

  return (
    <>
      {selected && (
        <p className="muted">已选中能力位 {selected}</p>
      )}
      <h3>学科能力位</h3>
      {error && <p className="error">能力位读取失败：{error}</p>}
      {labs.length === 0 && !error && (
        <p className="empty">尚未登记能力位。</p>
      )}
      <ul className="rows">
        {labs.map((l) => (
          <li key={l.lab_id}>
            <div className="row">
              <div className="row__top">
                <span className="row__title">{l.capability || l.lab_id}</span>
                <span
                  className={
                    l.availability === "available" ? "chip chip--ok" : "chip chip--warn"
                  }
                >
                  {l.availability}
                </span>
              </div>
              <div className="row__meta">
                <span>{l.discipline_code}</span>
                <span>{l.lab_id}</span>
              </div>
              {l.capability && (
                <div className="row__meta">{l.capability}</div>
              )}
              {l.gap_reason && (
                <div className="row__meta warn">缺口：{l.gap_reason}</div>
              )}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}

/** 任务/交付状态 → 徽标样式类。 */
function statusChipClass(status: string): string {
  switch (status) {
    case "running":
    case "active":
      return "chip chip--running";
    case "queued":
    case "pending":
    case "submitted":
      return "chip chip--queued";
    case "blocked":
    case "failed":
    case "rejected":
      return "chip chip--blocked";
    case "review":
    case "reviewing":
      return "chip chip--review";
    case "accepted":
    case "done":
    case "ready":
    case "signed_off":
      return "chip chip--ok";
    default:
      return "chip";
  }
}

export { agentLine };
