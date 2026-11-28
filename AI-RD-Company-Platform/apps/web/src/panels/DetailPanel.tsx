// 详情面板 —— 角色 / 房间 / 任务三类详情。
//
// 03b「双渲染栈集成契约」：面板数据全部来自业务 API，不从地图投影反推业务详情。
// 面板内的 Tab 序列不进入地图，地图内的 Tab 序列不进入面板 —— 两个独立焦点域
// （03b「焦点管理」）。
//
// 03「前端交付与验收」：必须可从指令找到任务，从任务打开运行及证据。

import { useEffect, useRef, useState } from "react";

import {
  fetchRunEvidence,
  fetchRun,
  fetchTask,
  fetchTaskRuns,
  type EvidenceItem,
  type RunDetail,
  type RunSummary,
  type TaskDetail,
} from "../api/client";
import { STATE_BADGE } from "../visual/palette";
import type { AgentProjection, RoomProjection } from "../visual/types";
import { agentLine, attentionText } from "./treeModel";

export interface DetailPanelProps {
  selection: { kind: "agent" | "room" | "lab"; id: string } | null;
  agent: AgentProjection | null;
  room: RoomProjection | null;
  /** 关闭详情后把焦点还给原元素。 */
  onClose: () => void;
}

export function DetailPanel({
  selection,
  agent,
  room,
  onClose,
}: DetailPanelProps) {
  const headingRef = useRef<HTMLHeadingElement | null>(null);

  useEffect(() => {
    if (selection) headingRef.current?.focus();
  }, [selection]);

  if (!selection) {
    return (
      <aside className="panel panel--detail" aria-label="详情面板">
        <p className="muted">未选中任何对象。在地图或列表中选择角色、房间或任务。</p>
      </aside>
    );
  }

  return (
    <aside className="panel panel--detail" aria-label="详情面板">
      <header className="panel__head">
        {selection.kind === "agent" && agent && (
          <AgentDetail agent={agent} headingRef={headingRef} />
        )}
        {selection.kind === "room" && room && (
          <RoomDetail room={room} headingRef={headingRef} />
        )}
        {selection.kind === "agent" && !agent && (
          <h2 ref={headingRef} tabIndex={-1}>
            角色 {selection.id}
          </h2>
        )}
        {selection.kind === "room" && !room && (
          <h2 ref={headingRef} tabIndex={-1}>
            房间 {selection.id}
          </h2>
        )}
        {selection.kind === "lab" && (
          <h2 ref={headingRef} tabIndex={-1}>
            能力位 {selection.id}
          </h2>
        )}
        <button type="button" className="btn" onClick={onClose}>
          关闭详情
        </button>
      </header>
      {selection.kind === "agent" && agent && <AgentBody agent={agent} />}
      {selection.kind === "room" && room && <RoomBody room={room} />}
      {selection.kind === "lab" && <LabBody labId={selection.id} />}
    </aside>
  );
}

function AgentDetail({
  agent,
  headingRef,
}: {
  agent: AgentProjection;
  headingRef: React.RefObject<HTMLHeadingElement | null>;
}) {
  const badge = STATE_BADGE[agent.state];
  return (
    <h2 ref={headingRef} tabIndex={-1}>
      {agent.display_name}
      <span className="state" style={{ color: badge.color }}>
        {badge.icon} {badge.label}
      </span>
    </h2>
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
    <div className="panel__body">
      <dl className="kv">
        <dt>岗位</dt>
        <dd>{agent.role_key}</dd>
        <dt>所在房间</dt>
        <dd>{agent.room_id || "—"}</dd>
        <dt>并行任务</dt>
        <dd>{agent.parallel_count}</dd>
        <dt>主要任务</dt>
        <dd>
          {agent.primary_task || "—"}
          <br />
          <code className="muted">{agent.task_id}</code>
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
    </div>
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
      <h4>证据</h4>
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

function RoomDetail({
  room,
  headingRef,
}: {
  room: RoomProjection;
  headingRef: React.RefObject<HTMLHeadingElement | null>;
}) {
  const att = attentionText(room.attention);
  return (
    <h2 ref={headingRef} tabIndex={-1}>
      {room.room.name}
      {att && <span className="state state--att"> · {att}</span>}
    </h2>
  );
}

function RoomBody({ room }: { room: RoomProjection }) {
  return (
    <div className="panel__body">
      <dl className="kv">
        <dt>房间标识</dt>
        <dd>
          <code>{room.room.room_id}</code>
        </dd>
        <dt>区域</dt>
        <dd>{room.room.zone}</dd>
        <dt>驻留角色</dt>
        <dd>{room.occupants}</dd>
        <dt>摘要</dt>
        <dd>{room.summary || "—"}</dd>
      </dl>
      <section>
        <h3>房间内角色</h3>
        {room.occupants === 0 && <p className="muted">当前无角色驻留。</p>}
        {room.summary && <p className="muted">{room.summary}</p>}
      </section>
    </div>
  );
}

function LabBody({ labId }: { labId: string }) {
  const [text, setText] = useState<string>("");
  useEffect(() => {
    let alive = true;
    fetch(`/api/v1/labs/${encodeURIComponent(labId)}`)
      .then((r) => r.json())
      .then((d: Record<string, unknown>) => {
        if (alive) {
          setText(
            `能力：${String(d.capability ?? "—")}\n` +
              `状态：${String(d.availability ?? "—")}\n` +
              `缺口：${String(d.gap_reason ?? "—")}`,
          );
        }
      })
      .catch(() => {
        if (alive) setText("能力位详情读取失败。");
      });
    return () => {
      alive = false;
    };
  }, [labId]);
  return (
    <div className="panel__body">
      <pre className="pre">{text || "读取中…"}</pre>
    </div>
  );
}

export { agentLine };
