# -*- coding: utf-8 -*-
"""自主执行：任务状态随执行自动推进。

闭环的最后一公里原本是手工的 —— 工具跑完了要有人手工把任务推到
submitted，复核结论也要有人手工登记。没有人手工点，任务就永远停在
queued，看起来像「研究不落地」。

这里把推进做成服务行为：
    Worker 领取作业   → 任务 queued → running
    运行成功          → 任务 running → submitted
    运行失败          → 任务 running → rework（返工态，自动重新排队）
    复核未通过        → 任务 submitted → rework，作业回到队列

所有推进都是幂等的：已经在目标态、或该迁移本就不允许时不动手。因此
手工推进与自动推进并存不会互相打架 —— 既有测试里显式推进到 submitted
的任务，本就不在 queued 态，自动推进不会插手。

推进只做状态机与乐观并发校验，不做权限校验。权限判定在 API 层，
这里的行为主体是服务身份（service:*），无代表他人签字的余地。
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from packages.db.models import Task
from packages.shared.errors import ApiError
from packages.shared.projects import transition_task
from packages.shared.state_machine import TASK_TRANSITIONS

# 返工轮次上限。超过就把任务转 blocked，不再自动重排。
#
# 返工的语义是「同样的输入换个种子再跑一遍」。若失败的原因是输入
# 本身错了（参数名不对、单位不对、模型没给齐），换个种子跑一万次
# 也还是错的 —— 每一轮都是一次完整的工具执行，成本与时长都真实发生。
#
# 没有上限时，一个参数错的脏任务会无限返工：作业的 max_attempts 被
# 每次返工抬高，attempt 单调增长，永远领得到，永远跑不完。实测中
# 出现过 revision 涨到八万、CPU 被烧穿的脏任务。
#
# 所以返工轮次必须有上限：超过上限就转 blocked，交给人看。blocked
# 是状态机里的合法状态，运维能一眼看出「这个任务卡在参数上，需要人
# 改参数」，而不是「它还在跑」。
REWORK_ROUND_LIMIT = 3

# 返工上限的判定标记。
#
# 返工轮次用尽时任务转 blocked，但 blocked 本身不是「永久停下」的信号
# —— 候选池为空、工具未准入导致的 blocked 任务，等条件具备后本来就该
# 重新派发。把两类 blocked 混为一谈会让调度器要么放跑脏任务、要么把
# 可恢复的任务永远钉死。
#
# 所以给「因返工上限而停下」的任务在 block_reason 里留一个可判定的
# 标记。调度器据此跳过：这类任务只能由人显式解阻（改参数或人工改派），
# 自动派发不得复活它 —— 否则返工上限形同虚设：派发层把作业从
# cancelled 拉回 pending、attempt 又涨一格，脏任务会永远返工下去。
REWORK_LIMIT_MARKER = "REWORK_LIMIT_REACHED"


def rework_limit_reached(task) -> bool:
    """判断任务是否因返工轮次用尽而停下。"""
    return REWORK_LIMIT_MARKER in (task.block_reason or "")

# 自主推进的行为主体。服务身份，不代任何人签字。
SERVICE_ACTOR = "service:autonomy"


def _move(session: Session, task: Task, to_status: str, actor_id: str,
          reason: str | None = None) -> bool:
    """幂等推进一次。

    返回 True 表示状态已到达目标态。迁移不在允许集合内、或乐观并发
    失配时返回 False —— 自主推进不打断主流程，冲突由调度层重新评估。
    """
    if task.status == to_status:
        return True
    if to_status not in TASK_TRANSITIONS.get(task.status, set()):
        return False
    try:
        transition_task(session, task_id=task.task_id, to_status=to_status,
                        expected_revision=task.revision, actor_id=actor_id,
                        reason=reason)
    except ApiError:
        return False
    return True


def advance_to_running(session: Session, task_id: str,
                       actor_id: str = SERVICE_ACTOR) -> str:
    """把任务推进到 running。

    仅当任务正处于 queued（或返工态 rework）时才动手：
    queued → running 是执行开始的标志；
    rework → ready → queued → running 是返工轮次的重新入队。
    处于其它状态（例如尚未落位的 draft）的任务保持原状 ——
    自动推进不得越权替人把尚未派发的任务推上执行台。
    """
    task = session.get(Task, task_id)
    if task is None:
        return "missing"
    if task.status == "running":
        return "running"
    if task.status == "rework":
        if not _move(session, task, "ready", actor_id):
            return task.status
    if task.status == "ready":
        if not _move(session, task, "queued", actor_id):
            return task.status
    if task.status != "queued":
        return task.status
    if not _move(session, task, "running", actor_id):
        return task.status
    return "running"


def advance_on_submit(session: Session, task_id: str, status: str, *,
                      reason: str | None = None,
                      actor_id: str = SERVICE_ACTOR,
                      has_results: bool | None = None) -> str:
    """运行结束后推进任务状态。

    completed → submitted（等待复核）；failed → rework（返工）。
    只有处于 running 的任务会被推进：由自动推进领到 running 的任务
    才由这里接手，尚未被自动推进接管的（如外部直接落位到 submitted
    的历史任务）保持原状。

    运行失败时同时把作业放回队列 —— 作业被置为 failed 就再没有下一次
    领取的机会，返工任务会永远停在返工态。

    复核任务（review_only）另作处理：它的成败不由工具退出码决定。
    工具退出码反映的是产出方的产物在复算环境下的表现 —— 那是**比对
    的对象**，不是复算任务自身的成败。复算任务的成败是「测到了东西
    没有」：测到了就进 submitted 等产出任务来比对；没测到（工具崩了、
    没留下校验结果）才算复算没做成，才进返工。
    """
    task = session.get(Task, task_id)
    if task is None:
        return "missing"
    if task.status != "running":
        return task.status

    if task.review_only:
        if has_results is None:
            has_results = status == "completed"
        if has_results:
            _move(session, task, "submitted", actor_id)
        else:
            _move(session, task, "rework", actor_id,
                  reason=reason or "复算未取得测量结果，待重跑")
            requeue_job(session, task_id, reason=reason or "复算未取得测量结果")
        return task.status

    if status == "completed":
        _move(session, task, "submitted", actor_id)
    else:
        _move(session, task, "rework", actor_id,
              reason=reason or "执行失败，待返工")
        requeue_job(session, task_id, reason=reason or "执行失败，待返工")
    return task.status


def requeue_job(session: Session, task_id: str, *, reason: str = "") -> bool:
    """把任务的作业放回队列，等待下一轮执行。

    复核未通过时调用。作业的 attempt 不回退 —— 运行记录以
    (task_id, attempt) 唯一，回退会与历史运行冲突；改为放宽一次尝试
    次数上限，使返工轮次真的能跑起来。

    **有轮次上限**。返工轮次由作业的 attempt 计数（attempt 从 1 起
    每领一次加一）。超过 REWORK_ROUND_LIMIT 轮就不再重排，而是把
    任务转 blocked 并取消作业 —— 没有这一步，一个参数错的脏任务会
    永远返工下去（max_attempts 被每次返工抬高，attempt 单调增长，
    永远领得到、永远跑不完），实测会把 CPU 烧穿。

    返回 True 表示作业已重排；False 表示没有作业、或已超上限而
    转了 blocked。
    """
    from sqlalchemy import select

    from packages.db.models import Job
    from packages.shared.core import now

    job = session.execute(
        select(Job).where(Job.task_id == task_id)).scalars().first()
    if job is None:
        return False

    attempt = int(job.attempt or 0)
    if attempt >= REWORK_ROUND_LIMIT:
        _block_on_rework_limit(session, job, attempt, reason)
        return False

    job.state = "pending"
    job.not_before = now()
    job.max_attempts = max(int(job.max_attempts or 3), attempt + 1)
    job.updated_at = now()
    session.flush()
    return True


def _block_on_rework_limit(session: Session, job, attempt: int,
                           reason: str) -> None:
    """返工轮次用尽：任务转 blocked，作业取消。

    作业取消而不置 failed —— 「失败」意味着还该再试；取消意味着
    不再自动重试，等人处理。

    任务从 rework 到 blocked 要走两步（rework → ready → blocked）：
    状态迁移表取自冻结的 02 文档，rework 的允许迁移只有 ready，
    不改表是硬约束。中间那一步是纯状态机的桥接，不改语义。
    """
    from packages.db.models import Task
    from packages.shared.core import now

    task = session.get(Task, job.task_id)
    detail = "返工 %d 轮仍未通过，已停止自动重试：%s [%s]" % (
        attempt, reason or "原因未记录", REWORK_LIMIT_MARKER)
    if task is not None and task.status in ("rework", "running", "submitted"):
        if task.status == "rework":
            _move(session, task, "ready", SERVICE_ACTOR,
                  reason="返工轮次用尽，转入人工处理")
        _move(session, task, "blocked", SERVICE_ACTOR, reason=detail)
    if job.state not in ("succeeded", "cancelled"):
        job.state = "cancelled"
        job.updated_at = now()
    session.flush()


def promote_rework_tasks(session: Session, actor_id: str = SERVICE_ACTOR) -> list[str]:
    """把返工态的任务重新推回就绪态，等待调度器派发。

    返工的路径是 rework → ready → queued → running。推进到 ready 就停：
    再往后是调度器的事，落位与派发不该由自主层代劳。

    只有作业确实回到队列（pending）的返工任务才被推进 —— 否则会推出
    一个没有作业、永远跑不起来的空任务。

    推进前换一次随机种子：同一参数、同一 seed 重跑会逐位复现上一次的
    结果，统计判据在边界上抖动时返工必然再次失败，形成死循环。
    """
    from sqlalchemy import select

    from packages.db.models import Job

    out: list[str] = []
    tasks = session.execute(
        select(Task).where(Task.status == "rework")).scalars().all()
    for task in tasks:
        job = session.execute(
            select(Job).where(Job.task_id == task.task_id)).scalars().first()
        if job is None or job.state != "pending":
            continue
        _reseed(task)
        if _move(session, task, "ready", actor_id,
                 reason="返工完成，重新入队"):
            out.append(task.task_id)
    return out


def _reseed(task: Task) -> None:
    """返工时换一次种子。

    只改登记了 seed 的输入项；种子由工具版本登记的缺省值兜底时
    动不了 —— 那类工具的返工靠重跑同一确定性流程解决。
    """
    inputs = task.inputs or []
    if not isinstance(inputs, list):
        return
    changed = False
    new_inputs = []
    for item in inputs:
        if isinstance(item, dict) and "seed" in item:
            seed = item.get("seed")
            if isinstance(seed, int) and not isinstance(seed, bool):
                item = dict(item)
                item["seed"] = seed + 1
                changed = True
        new_inputs.append(item)
    if changed:
        # 换新列表：JSON 列按值比较，原地改字典不会被 SQLAlchemy 察觉。
        task.inputs = new_inputs


__all__ = ["SERVICE_ACTOR", "REWORK_ROUND_LIMIT", "advance_to_running",
           "advance_on_submit", "requeue_job", "promote_rework_tasks"]
