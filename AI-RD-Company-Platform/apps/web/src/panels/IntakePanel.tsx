// CEO 指令台 —— 提需求、看澄清、答问题。
//
// 用户只当 CEO：提需求，其余全部交给公司。这里是 CEO 唯一的输入口 ——
// 提完需求之后，理解、澄清、拆解、派发、执行、复核、交付都是公司自己走。
//
// 待澄清的问题是公司的提问，不是表单校验。答完最后一个问题，指令状态
// 回到「已理解」，调度器随即再理解一次并冻结需求版本、拆出任务。

import { useCallback, useEffect, useState } from "react";

import {
  answerClarification,
  fetchClarifications,
  fetchDirections,
  submitDirection,
  type ClarificationItem,
  type DirectionSummary,
} from "../api/client";

export interface IntakePanelProps {
  projectId: string | null;
}

const STATUS_LABEL: Record<string, string> = {
  submitted: "已提交，待理解",
  analyzing: "理解中",
  analyzed: "已理解",
  clarifying: "待澄清",
  frozen: "已冻结需求",
  cancelled: "已取消",
};

const DIMENSION_LABEL: Record<string, string> = {
  objective: "目标",
  scope: "范围",
  acceptance: "验收",
  constraint: "约束",
  priority: "优先级",
};

export function IntakePanel({ projectId }: IntakePanelProps) {
  const [directions, setDirections] = useState<DirectionSummary[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [questions, setQuestions] = useState<ClarificationItem[]>([]);
  const [instruction, setInstruction] = useState("");
  const [targetOs, setTargetOs] = useState("");
  const [deliveryFormat, setDeliveryFormat] = useState("zip");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadDirections = useCallback(() => {
    if (!projectId) return;
    fetchDirections(projectId)
      .then((r) => {
        const items = r.items ?? [];
        setDirections(items);
        setSelectedId((prev) =>
          prev && items.some((d) => d.direction_id === prev)
            ? prev
            : items[0]?.direction_id ?? null,
        );
      })
      .catch((e: Error) => setError(e.message));
  }, [projectId]);

  useEffect(() => {
    loadDirections();
  }, [loadDirections]);

  // 选中指令 → 读它的澄清问题。
  useEffect(() => {
    if (!selectedId) {
      setQuestions([]);
      return;
    }
    let alive = true;
    fetchClarifications(selectedId)
      .then((r) => {
        if (alive) setQuestions(r.items ?? []);
      })
      .catch((e: Error) => {
        if (alive) setError(e.message);
      });
    return () => {
      alive = false;
    };
  }, [selectedId]);

  const submit = useCallback(async () => {
    if (!projectId) return;
    const text = instruction.trim();
    if (!text) {
      setError("需求正文不得为空");
      return;
    }
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await submitDirection(projectId, {
        instruction: text,
        target_os: targetOs.trim(),
        delivery_format: deliveryFormat
          .split(/[,，\s]+/)
          .map((s) => s.trim())
          .filter(Boolean),
        budget: { amount: 100 },
      });
      setInstruction("");
      setNotice(
        `需求已提交（${res.direction_id}）。公司会自行理解、澄清、拆解并执行。`,
      );
      loadDirections();
      setSelectedId(res.direction_id);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }, [projectId, instruction, targetOs, deliveryFormat, loadDirections]);

  const answer = useCallback(
    async (questionId: string, text: string) => {
      if (!selectedId) return;
      setBusy(true);
      setError(null);
      try {
        const res = await answerClarification(selectedId, questionId, text);
        const r = await fetchClarifications(selectedId);
        setQuestions(r.items ?? []);
        setNotice(
          res.pending_count > 0
            ? `答复已记录，还有 ${res.pending_count} 个问题待答。`
            : "答复已记录。公司将重新理解需求并冻结需求版本。",
        );
        loadDirections();
      } catch (e) {
        setError((e as Error).message);
      } finally {
        setBusy(false);
      }
    },
    [selectedId, loadDirections],
  );

  const selected = directions.find((d) => d.direction_id === selectedId) ?? null;
  const pending = questions.filter((q) => !q.answer);

  return (
    <div className="intake">
      <section className="intake__compose">
        <h3>提出需求</h3>
        <p className="intake__hint">
          说清要什么、交付什么、怎么算合格。剩下的公司自己办 —— 理解、拆解、
          派人、执行、复核、交付全程自主。
        </p>
        <label className="intake__field">
          需求正文
          <textarea
            rows={5}
            value={instruction}
            placeholder="例如：做一条 QPSK 链路的误码率实测，交付数据 CSV 与曲线图，误码率要落在理论值 15% 相对容差内。"
            onChange={(e) => setInstruction(e.target.value)}
          />
        </label>
        <label className="intake__field">
          目标运行环境
          <input
            type="text"
            value={targetOs}
            placeholder="linux-x86_64"
            onChange={(e) => setTargetOs(e.target.value)}
          />
        </label>
        <label className="intake__field">
          交付格式
          <input
            type="text"
            value={deliveryFormat}
            placeholder="zip, csv"
            onChange={(e) => setDeliveryFormat(e.target.value)}
          />
        </label>
        <button
          type="button"
          className="btn btn--primary"
          disabled={busy || !projectId}
          onClick={() => void submit()}
        >
          提交需求
        </button>
        {error && <p className="banner banner--error">{error}</p>}
        {notice && <p className="banner banner--ok">{notice}</p>}
      </section>

      <section className="intake__directions">
        <h3>已提需求</h3>
        {directions.length === 0 && <p className="empty">还没有提过需求。</p>}
        <ul className="rows">
          {directions.map((d) => (
            <li key={d.direction_id}>
              <button
                type="button"
                className={d.direction_id === selectedId ? "row row--on" : "row"}
                onClick={() => setSelectedId(d.direction_id)}
              >
                <div className="row__top">
                  <span className="row__title">
                    {d.target_os || "未指定环境"}
                  </span>
                  <span className="chip">
                    {STATUS_LABEL[d.status] ?? d.status}
                  </span>
                </div>
                <div className="row__meta">
                  <code>{d.direction_id}</code>
                </div>
              </button>
            </li>
          ))}
        </ul>
      </section>

      <section className="intake__questions">
        <h3>
          待澄清问题
          {pending.length > 0 && (
            <span className="tab__count">{pending.length}</span>
          )}
        </h3>
        {!selected && <p className="empty">先选一条需求。</p>}
        {selected && questions.length === 0 && (
          <p className="empty">
            公司正在理解这条需求，尚无澄清问题。
          </p>
        )}
        {questions.map((q) => (
          <ClarificationCard
            key={q.question_id}
            question={q}
            disabled={busy}
            onAnswer={(text) => void answer(q.question_id, text)}
          />
        ))}
      </section>
    </div>
  );
}

/** 单个澄清问题卡片。已答复的折叠为只读，待答的给输入框。 */
function ClarificationCard({
  question,
  disabled,
  onAnswer,
}: {
  question: ClarificationItem;
  disabled: boolean;
  onAnswer: (text: string) => void;
}) {
  const [text, setText] = useState("");
  const answered = Boolean(question.answer);

  return (
    <article className="clar">
      <p className="clar__meta">
        <span className="chip">
          {DIMENSION_LABEL[question.dimension] ?? question.dimension}
        </span>
        {question.blocking && <span className="chip chip--warn">阻塞</span>}
      </p>
      <p className="clar__q">{question.question}</p>
      {answered ? (
        <p className="clar__a">
          <span className="muted">已答复：</span>
          {question.answer}
        </p>
      ) : (
        <div className="clar__form">
          <input
            type="text"
            value={text}
            aria-label={`答复：${question.question}`}
            placeholder="给公司的答复"
            onChange={(e) => setText(e.target.value)}
          />
          <button
            type="button"
            className="btn"
            disabled={disabled || !text.trim()}
            onClick={() => onAnswer(text.trim())}
          >
            答复
          </button>
        </div>
      )}
    </article>
  );
}
