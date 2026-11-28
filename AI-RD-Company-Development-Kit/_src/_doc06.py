# -*- coding: utf-8 -*-
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _build import Builder

b = Builder(
    "AI 研发公司 API 与事件契约",
    "06  接口面 事件目录与错误码",
    "本文件是 02 的执行级配套，冻结接口面与事件面。02 定义了模块边界与核心机制，本文件给出可直接生成 OpenAPI 与客户端类型的完整契约。所有实现阶段的接口变更必须先改本文件，再改代码。"
)

b.h1("契约治理规则")
b.li([
    "packages/contracts 存放本文件的机器可读版本：openapi.yaml、events.yaml 与生成的客户端类型，三者由同一次构建产出。",
    "破坏性变更必须提升 major 版本并在 changelog 记录；新增可选字段视为非破坏性变更。",
    "接口与事件的契约测试属于强制项，CI 中缺失即失败，不允许先合入代码再补契约。",
    "本文件列出的端点与事件是封闭清单。清单外的接口不得存在于实现中，需要新增时先修改本文件。",
    "所有响应遵循统一信封；所有写操作接受幂等键；所有分页使用游标而非偏移。",
])
b.note("对应 05 的阶段划分：P01 的第一交付物是本契约的机器可读版本冻结，而不是仓库骨架本身。P02 之后所有模块提示词均以本契约为准。")

b.h1("通用约定")
b.h2("响应信封")
b.code('''{
  "data": { },
  "meta": {
    "schema_version": 1,
    "correlation_id": "trace_83",
    "next_cursor": "eyJvIjoxMDB9",
    "server_time": "2026-01-01T00:00:00Z"
  }
}''')
b.p("错误响应不使用 data 字段，改为下列结构，error_code 稳定且可编程判断。")
b.code('''{
  "error": {
    "code": "REVISION_CONFLICT",
    "message": "任务已被他人更新，请重新读取最新版本",
    "retryable": false,
    "correlation_id": "trace_83",
    "field_errors": [
      { "field": "expected_revision", "reason": "expected 7, actual 9" }
    ],
    "recovery": { "action": "refetch", "target": "/v1/tasks/task_9" }
  }
}''')
b.li([
    "error.code 取值见「错误码」章全集，不得自由扩展。",
    "retryable 为布尔值，界面据此决定是否自动重试还是提示人工处理。",
    "recovery 指出界面的下一步动作：refetch 重读、retry 重试同一请求、escalate 升级给上级、await_approval 等待审批。",
    "correlation_id 必须回显到日志与审计，前端在错误提示中展示给用户用于报障。",
])

b.h2("幂等键")
b.p("所有 POST 与 PATCH 写操作接受请求头 Idempotency-Key，格式为不超过 128 字符的字符串，推荐使用调用方生成的 UUID。")
b.table(
    ["范围", "行为"],
    [
        ["键的作用域", "由 HTTP 方法加规范化后的请求路径加主体身份共同确定，即不同用户可复用同一键值"],
        ["保存期", "24 小时"],
        ["重复请求", "返回首次成功请求的完整响应，响应头附 X-Idempotent-Replay: true，不重复执行副作用"],
        ["键冲突", "同一键配不同请求体返回 422 IDEMPOTENCY_KEY_REUSED"],
        ["适用范围", "指令提交、任务状态变更、复核登记、签收、行动项创建、运行结果提交"],
    ],
    [3, 12])
b.note("租约领取与运行结果提交另有基于 attempt 的去重，不依赖幂等键；两者并存时以运行记录的 attempt 唯一约束为准。")

b.h2("乐观并发与游标")
b.li([
    "写操作可携带 expected_revision，值为资源当前 revision 整数；不匹配返回 409 REVISION_CONFLICT 并在 field_errors 中给出实际值。",
    "expected_revision 为可选但强烈建议；状态迁移类接口必填。",
    "列表分页使用游标，next_cursor 为不透明字符串，客户端不得解析其内容。",
    "服务端对游标结果集做快照隔离，保证同一游标翻页期间不出现重复或遗漏。",
])

b.h2("认证")
b.p("认证方案见 07 的「身份与认证」章。三类主体使用三类凭据，全部经 Authorization 头携带。平台为单用户自用，仅存在一个 root 人类身份，由部署时初始化，不提供注册与账号管理接口。")
b.table(
    ["主体", "凭据形式", "令牌内容", "有效期"],
    [
        ["人类用户（CEO 等）", "会话 Cookie，HttpOnly、Secure、SameSite=Strict，或 Bearer 用户令牌",
         "sub(user_id)、org_ids、roles、session_id", "会话 8 小时可续，令牌 30 分钟"],
        ["智能体", "Bearer 工作负载令牌，由服务端用 agent_secret 换取",
         "sub(agent_id)、org_id、role_ids、project_ids、scope、jti", "15 分钟"],
        ["服务与工具执行器", "Bearer 服务令牌，签发给具体运行实例",
         "sub(run_id)、tool_id、tool_version、project_id、input_refs、output_scope、jti", "单次运行有效，最长 2 小时"],
    ],
    [3, 4, 6, 3])
b.li([
    "智能体令牌为短期，智能体长期身份由服务端持有的 agent_secret 换取，不把长期密钥放进提示词或日志。",
    "令牌不进入 SSE 事件载荷；订阅 SSE 时通过查询参数携带一次性订阅票据，票据由普通接口换取。",
    "服务令牌同时携带 input_refs 与 output_scope，使执行器在密码学层面无法读取未授权输入或写入越界输出。",
])

b.h1("端点目录")
b.p("共 84 个端点，按资源分组。来源列标注该端点在 02 已有端点清单中出现过，还是由本文件首次定义；来源列只说明设计归属，不影响实现义务，全部 84 个端点均须实现。")

b.h2("项目与指令")
b.table(
    ["方法与路径", "用途", "关键参数", "权限", "来源"],
    [
        ["POST /v1/projects", "创建项目", "name、domain、target_os、budget、deadline", "ceo", "本文件新增"],
        ["GET /v1/projects", "项目列表，支持筛选与分页", "status、owner_org、cursor、limit", "member", "本文件新增"],
        ["GET /v1/projects/{id}", "项目详情", "—", "member", "本文件新增"],
        ["PATCH /v1/projects/{id}", "更新项目元数据与预算", "expected_revision", "ceo", "本文件新增"],
        ["POST /v1/projects/{id}/directions", "提交 CEO 指令及附件引用", "instruction、attachments、target_os、delivery_format、budget、deadline、acceptance", "ceo", "02 已有"],
        ["GET /v1/projects/{id}/directions", "指令历史", "cursor", "member", "本文件新增"],
        ["GET /v1/directions/{id}", "指令详情与意图分析结果", "—", "member", "本文件新增"],
        ["GET /v1/directions/{id}/clarifications", "待澄清事项清单", "—", "member", "本文件新增"],
        ["POST /v1/directions/{id}/clarifications/{qid}/answer", "CEO 答复澄清问题", "answer", "ceo", "本文件新增"],
        ["GET /v1/projects/{id}/snapshot", "项目状态快照、任务摘要与事件游标", "include", "member", "02 已有"],
        ["GET /v1/projects/{id}/events", "SSE 增量事件订阅", "Last-Event-ID、types、since_seq", "member", "02 已有"],
        ["GET /v1/projects/{id}/timeline", "项目活动时间线", "cursor、entity_type、actor_id", "member", "本文件新增"],
        ["GET /v1/projects/{id}/dependencies", "跨项目依赖图", "—", "member", "本文件新增"],
        ["POST /v1/projects/{id}/status", "项目状态迁移", "to_status、expected_revision、reason", "ceo", "本文件新增"],
        ["GET /v1/projects/{id}/milestones", "里程碑与截止条件", "—", "member", "本文件新增"],
        ["GET /v1/disciplines", "学科范围登记表，含研究增量与接入顺序", "status、institute", "member", "本文件新增"],
        ["GET /v1/disciplines/{code}", "单个学科的完整登记", "—", "member", "本文件新增"],
    ],
    [5, 3.2, 4, 1.4, 2.4])

b.h2("需求 任务与验收")
b.table(
    ["方法与路径", "用途", "关键参数", "权限", "来源"],
    [
        ["GET /v1/projects/{id}/requirements", "需求版本列表", "cursor", "member", "本文件新增"],
        ["POST /v1/projects/{id}/requirements", "冻结新需求版本", "base_version、deliverables、constraints、acceptance_criteria", "pm", "本文件新增"],
        ["GET /v1/requirements/{id}", "需求版本详情与差异", "—", "member", "本文件新增"],
        ["GET /v1/requirements/{id}/diff", "与基线版本的差异", "base_version", "member", "本文件新增"],
        ["POST /v1/requirements/{id}/approvals", "申请变更审批", "change_summary、affected_criterion_ids", "supervisor", "本文件新增"],
        ["GET /v1/requirements/{id}/approvals", "审批记录", "—", "member", "本文件新增"],
        ["GET /v1/projects/{id}/criteria", "验收矩阵", "mandatory_only、status", "member", "本文件新增"],
        ["GET /v1/projects/{id}/criteria/{cid}", "单项验收条件详情与结果", "—", "member", "本文件新增"],
        ["GET /v1/projects/{id}/tasks", "任务列表，支持状态与负责人筛选", "status、owner_id、criterion_ids、cursor", "member", "本文件新增"],
        ["POST /v1/projects/{id}/tasks", "创建任务", "key、parent_id、owner_id、inputs、outputs、depends_on、criterion_ids、priority", "pm", "本文件新增"],
        ["GET /v1/tasks/{id}", "任务详情", "—", "member", "本文件新增"],
        ["PATCH /v1/tasks/{id}", "修改任务范围、负责人、优先级", "expected_revision", "supervisor", "本文件新增"],
        ["POST /v1/tasks/{id}/transitions", "受控状态变更", "to_status、expected_revision、reason、evidence_refs", "按状态判定", "02 已有"],
        ["GET /v1/tasks/{id}/dependencies", "前置与后继任务", "—", "member", "本文件新增"],
        ["GET /v1/tasks/{id}/runs", "该任务的全部运行记录", "cursor", "member", "本文件新增"],
        ["GET /v1/tasks/{id}/history", "可重放的状态历史", "cursor", "member", "本文件新增"],
    ],
    [5, 3.2, 4, 1.4, 2.4])

b.h2("运行 证据与产物")
b.table(
    ["方法与路径", "用途", "关键参数", "权限", "来源"],
    [
        ["POST /v1/jobs/{id}/lease", "Worker 领取作业并取得租约代次", "worker_id、lease_seconds", "service", "本文件新增"],
        ["POST /v1/jobs/{id}/lease/renew", "续租", "lease_token、lease_seconds", "service", "本文件新增"],
        ["POST /v1/jobs/{id}/cancel", "人工取消或抢占作业，作废当前租约", "reason", "ceo", "本文件新增"],
        ["POST /v1/jobs/reclaim", "回收超时租约，作业回队", "job_id", "service", "本文件新增"],
        ["POST /v1/runs", "提交运行结果", "task_id、attempt、tool_version、input_digests、exit_code、output_refs、logs_ref、validation_results", "service", "本文件新增"],
        ["GET /v1/runs/{id}", "运行详情", "—", "member", "本文件新增"],
        ["GET /v1/runs/{id}/logs", "运行日志", "tail、level", "member", "本文件新增"],
        ["GET /v1/runs/{id}/evidence", "运行关联证据", "—", "member", "本文件新增"],
        ["GET /v1/tools", "已注册工具与能力清单", "capability、availability", "member", "本文件新增"],
        ["GET /v1/tools/{id}", "工具规格详情", "—", "member", "本文件新增"],
        ["GET /v1/labs", "实验室能力与接入状态", "status、discipline_code", "member", "本文件新增"],
        ["GET /v1/labs/{id}", "单个实验室能力详情与缺口说明", "—", "member", "本文件新增"],
        ["GET /v1/labs/{id}/activation", "该能力的准入条件与最近验证记录", "—", "member", "本文件新增"],
        ["POST /v1/labs/{id}/activation/verify", "执行准入验证并更新接入状态", "sample_ref", "qa", "本文件新增"],
        ["GET /v1/artifacts", "产物列表", "project_id、type、cursor", "member", "本文件新增"],
        ["GET /v1/artifacts/{id}", "产物版本详情", "—", "member", "本文件新增"],
        ["GET /v1/artifacts/{id}/download", "发放短有效期下载凭据", "version_id", "member", "02 已有"],
        ["GET /v1/downloads", "凭据兑换下载内容", "ticket", "member", "02 已有"],
    ],
    [5, 3.2, 4, 1.4, 2.4])

b.h2("复核 会议与知识")
b.table(
    ["方法与路径", "用途", "关键参数", "权限", "来源"],
    [
        ["POST /v1/tasks/{id}/reviews", "登记复核结论", "results、decision、next_actions、artifact_versions", "reviewer", "02 已有"],
        ["GET /v1/tasks/{id}/reviews", "复核历史", "—", "member", "本文件新增"],
        ["GET /v1/reviews/{id}", "复核详情", "—", "member", "本文件新增"],
        ["GET /v1/threads", "会话列表", "project_id、participant", "member", "本文件新增"],
        ["POST /v1/threads", "创建会话", "project_id、title、participants、related_task_ids", "member", "本文件新增"],
        ["POST /v1/threads/{id}/messages", "发送消息", "body、recipient_scope、attachments、task_id", "member", "本文件新增"],
        ["POST /v1/meetings", "发起异步会议", "agenda、participants、related_tasks", "member", "本文件新增"],
        ["GET /v1/meetings/{id}", "会议详情与逐轮发言", "—", "member", "本文件新增"],
        ["POST /v1/meetings/{id}/rounds", "提交一轮发言、决议与行动项", "statements、decisions、action_items、idempotency_key", "participant", "本文件新增"],
        ["POST /v1/meetings/{id}/cancel", "取消会议", "reason", "participant", "本文件新增"],
        ["POST /v1/meetings/{id}/action-items/{aid}/confirm", "确认行动项并派发任务", "idempotency_key、task_spec", "participant", "本文件新增"],
        ["GET /v1/sources", "资料检索", "q、project_id、filters、mode", "member", "本文件新增"],
        ["GET /v1/sources/{id}", "资料详情与引用定位", "—", "member", "本文件新增"],
        ["GET /v1/agents/{id}/memory", "该智能体可见的记忆条目", "scope、project_id", "self_or_supervisor", "本文件新增"],
        ["GET /v1/agents/{id}/timeline", "模型调用、任务、会议、记忆变更摘要", "cursor、kind", "self_or_supervisor", "02 已有"],
    ],
    [5, 3.2, 4, 1.4, 2.4])

b.h2("记忆")
b.p("本组端点对应 10 记忆模型。写入需通过来源可核验、无冲突未处理、敏感性已分级三项准入检查。")
b.table(
    ["方法与路径", "用途", "关键参数", "权限", "来源"],
    [
        ["POST /v1/agents/{id}/memory", "写入记忆条目", "kind、content_ref、source_refs、scope、sensitivity、access_level", "self_or_supervisor", "本文件新增"],
        ["GET /v1/agents/{id}/memory/search", "召回记忆条目", "q、scope、kind、status、project_id、filters、limit", "self_or_supervisor", "本文件新增"],
        ["GET /v1/memory/{id}", "记忆条目详情与来源", "—", "member", "本文件新增"],
        ["POST /v1/memory/{id}/correct", "人工纠正并生成新版本", "content_ref、source_refs、reason", "self_or_supervisor", "本文件新增"],
        ["POST /v1/memory/{id}/retract", "撤回并标记失效", "reason", "self_or_supervisor", "本文件新增"],
        ["GET /v1/knowledge/sources", "共享知识库检索", "q、project_id、source_ref、filters、mode", "member", "本文件新增"],
    ],
    [5, 3.2, 4, 1.4, 2.4])

b.h2("交付 签收与审计")
b.table(
    ["方法与路径", "用途", "关键参数", "权限", "来源"],
    [
        ["POST /v1/releases", "创建发布候选并冻结版本", "requirement_version、items、target_os", "qa", "本文件新增"],
        ["GET /v1/releases/{id}", "发布详情与清单", "—", "member", "本文件新增"],
        ["GET /v1/releases/{id}/bundle", "获取交付包", "—", "member", "本文件新增"],
        ["POST /v1/releases/{id}/verify", "登记成品包复验结果", "zip_sha256、target_environment、results", "qa", "本文件新增"],
        ["POST /v1/releases/{id}/signoff", "CEO 签收冻结版本", "decision、reason", "ceo", "02 已有"],
        ["GET /v1/audit", "审计查询与导出", "project_id、actor_id、artifact_id、from、to、format", "auditor", "本文件新增"],
        ["GET /v1/agents", "人员与岗位列表", "org_id、role", "member", "本文件新增"],
        ["GET /v1/agents/{id}", "身份、岗位、上级、模型配置摘要", "—", "member", "本文件新增"],
    ],
    [5, 3.2, 4, 1.4, 2.4])
b.note("权限列中的角色代号：ceo 为人类 CEO；pm 为总部项目管理部；supervisor 为部门主管；reviewer 为独立复核人；qa 为质量验证与交付部；executor 为执行智能体；service 为服务与工具执行器；member 为项目成员；auditor 为审计角色；self_or_supervisor 表示本人或其直接上级。")

b.h2("调度与工具")
b.p("本组端点对应 11 智能体调度与 12 研究工具登记册。改派与自动派发同样经过硬过滤与独立性检查，不可绕过。")
b.table(
    ["方法与路径", "用途", "关键参数", "权限", "来源"],
    [
        ["POST /v1/scheduler/queue", "调度队列视图", "project_id、state、reason、limit", "member", "本文件新增"],
        ["POST /v1/tasks/{id}/dispatch", "人工改派", "agent_id、expected_revision、reason", "supervisor", "本文件新增"],
        ["GET /v1/agents/{id}/profile", "岗位能力画像", "—", "member", "本文件新增"],
        ["GET /v1/tools/{id}/spec", "工具规格完整字段", "—", "member", "本文件新增"],
    ],
    [5, 3.2, 4, 1.4, 2.4])

b.h1("事件目录")
b.p("事件信封格式见 02。本节给出全部事件类型及其载荷字段。事件按资源分类，seq 在项目内单调递增。")
b.table(
    ["事件类型", "触发时机", "载荷字段"],
    [
        ["project.created", "项目建立", "project_id、name、domain、budget"],
        ["project.status_changed", "项目状态迁移", "from、to、reason、actor_id"],
        ["project.paused", "项目暂停", "reason、scope、resume_condition"],
        ["project.budget_exceeded", "预算超限", "limit、spent、projected、suspended_jobs"],
        ["direction.submitted", "CEO 提交指令", "direction_id、instruction_digest、attachment_ids"],
        ["direction.analyzed", "意图分析完成", "requirement_version_id、confidence_by_dimension、assumptions、clarifications"],
        ["direction.clarification_requested", "生成待澄清问题", "questions、blocking_criterion_ids"],
        ["direction.clarification_answered", "CEO 答复", "question_id、answer"],
        ["requirement.frozen", "需求版本冻结", "requirement_version_id、criterion_ids、base_version"],
        ["requirement.change_requested", "申请变更验收条件", "approval_id、affected_criterion_ids、change_summary"],
        ["task.created", "任务建立", "task_id、parent_id、owner_id、criterion_ids、depends_on"],
        ["task.transitioned", "任务状态迁移", "task_id、from、to、reason、revision"],
        ["task.blocked", "任务阻塞", "task_id、reason、blocking_task_ids、owner_id、escalation_level"],
        ["task.assigned", "责任人变更", "task_id、from_owner、to_owner"],
        ["task.review_requested", "提交复核", "task_id、review_id、criterion_ids、artifact_ids"],
        ["task.review_failed", "复核不通过", "task_id、review_id、failed_criterion_ids、owner_id、retest_scope"],
        ["task.accepted", "复核通过", "task_id、review_id、requirement_version_id"],
        ["run.started", "运行开始", "run_id、task_id、attempt、tool_version、runtime_digest"],
        ["run.completed", "运行结束", "run_id、exit_code、duration_ms、output_ids"],
        ["run.failed", "运行失败", "run_id、exit_code、failure_reason、retryable、attempt"],
        ["run.timeout", "运行超时", "run_id、limit、elapsed"],
        ["run.cancelled", "运行被取消", "run_id、cancelled_by、partial_outputs"],
        ["evidence.recorded", "证据登记", "evidence_id、run_id、kind、digest、source_ref"],
        ["artifact.versioned", "产物版本产生", "artifact_id、version_id、sha256、media_type、role"],
        ["meeting.started", "会议开始", "meeting_id、agenda、participants"],
        ["meeting.round_completed", "一轮发言结束", "meeting_id、round_index、statements"],
        ["meeting.decision_recorded", "决议记录", "meeting_id、decision_id、statement、objections"],
        ["meeting.action_item_confirmed", "行动项确认并派发", "action_item_id、task_id、idempotency_key"],
        ["meeting.cancelled", "会议取消", "meeting_id、reason、cancelled_by"],
        ["agent.model_invoked", "模型调用完成", "agent_id、model_profile_id、model_id、tokens、duration_ms、schema_valid"],
        ["agent.model_degraded", "模型降级路由", "agent_id、from_model、to_model、reason、data_policy_check"],
        ["agent.memory_written", "记忆写入", "agent_id、scope、source_refs、entry_id"],
        ["agent.memory_recalled", "记忆召回", "agent_id、entry_ids、query_digest、scope"],
        ["agent.memory_corrected", "记忆人工纠正", "entry_id、from_revision、to_revision、reason"],
        ["agent.memory_retracted", "记忆撤回失效", "entry_id、reason、superseded_by"],
        ["scheduler.task_dispatched", "任务派发落位", "task_id、agent_id、candidate_count、score"],
        ["scheduler.dispatch_blocked", "派发被阻塞", "task_id、reason_code、rejected_candidate_count"],
        ["scheduler.capability_matched", "能力匹配完成", "task_id、required_capabilities、matched_capabilities"],
        ["scheduler.agent_overloaded", "智能体负载超限", "agent_id、current_load、max_concurrency"],
        ["tool.spec_updated", "工具规格变更", "tool_id、from_version、to_version、availability"],
        ["release.candidate_created", "发布候选冻结", "release_id、requirement_version_id、zip_sha256、item_count"],
        ["release.verification_recorded", "成品包复验记录", "release_id、zip_sha256、target_environment、passed"],
        ["release.ready", "待签收", "release_id、zip_sha256、criterion_results"],
        ["release.signed_off", "CEO 签收", "release_id、signoff_id、decision、reason"],
        ["release.rejected", "CEO 退回", "release_id、decision、reason、required_changes"],
        ["tool.availability_changed", "工具或实验室接入状态变化", "tool_id、lab_id、from、to、gap_reason"],
        ["lab.registered", "学科能力登记", "lab_id、discipline_code、capability、availability、gap_reason"],
        ["lab.activation_verified", "能力准入验证通过", "lab_id、sample_ref、verified_tool_version"],
        ["integrity.violation_detected", "研究诚信控制命中", "rule、subject_id、object_id、action"],
        ["policy.access_revoked", "权限撤销", "subject_id、scope、effective_at"],
    ],
    [4, 4, 8])
b.li([
    "事件载荷只携带显示与索引所需字段；证据、日志与附件内容通过对应读取接口获取。",
    "客户端按事件 id 去重，按 seq 判断顺序；seq 落后于服务端水位过多时改用快照重建投影。",
    "reconnect 时客户端携带 Last-Event-ID 或 since_seq；游标失效返回 409 CURSOR_EXPIRED，客户端必须重新拉取快照。",
    "订阅时可按 types 过滤，但客户端至少应订阅 task、run、release 三类事件以维持界面基本正确性。",
])

b.h1("错误码")
b.p("错误码按前缀分组。前缀与语义固定，新增错误码需在本表登记，禁止在实现中临时创造。")
b.table(
    ["错误码", "HTTP", "含义", "retryable", "界面动作"],
    [
        ["MODEL_NOT_CONFIGURED", "409", "该岗位无可用模型配置", "否", "提示管理员配置模型，升级给主管"],
        ["MODEL_POLICY_DENIED", "403", "模型端点不接收该数据等级", "否", "升级给平台管理员"],
        ["MODEL_RATE_LIMITED", "429", "外部模型限流", "是", "按退避自动重试"],
        ["MODEL_SCHEMA_INVALID", "422", "模型输出不符合 schema，修复次数已用尽", "否", "升级给主管"],
        ["MODEL_TIMEOUT", "504", "模型调用超时", "是", "重试，超过上限后升级"],
        ["TOOL_TIMEOUT", "504", "工具执行超时", "是", "重试，超过上限后升级"],
        ["TOOL_FAILED", "200", "工具以非零退出码结束，body 记录退出原因", "视情况", "任务进入返工"],
        ["TOOL_NOT_REGISTERED", "400", "工具未注册或未接入", "否", "在地图标记待接入"],
        ["TOOL_INPUT_INVALID", "422", "工具输入不符合 schema", "否", "退回执行者修正"],
        ["TOOL_PERMISSION_DENIED", "403", "工具无权访问指定输入或路径", "否", "升级给平台管理员"],
        ["ARTIFACT_MISSING", "404", "产物或版本不存在或不可见", "否", "刷新清单"],
        ["ARTIFACT_HASH_MISMATCH", "422", "产物哈希与登记值不符", "否", "标记交付包失效，重新生成"],
        ["REVIEW_REQUIRED", "409", "该操作需要先通过复核", "否", "跳转复核面板"],
        ["REVIEW_SELF_CONFLICT", "403", "复核人不得复核自己提交的产物", "否", "重新指派复核人"],
        ["REVISION_CONFLICT", "409", "expected_revision 与当前值不符", "否", "重读最新版本"],
        ["IDEMPOTENCY_KEY_REUSED", "422", "同一幂等键配不同请求体", "否", "更换幂等键"],
        ["CURSOR_EXPIRED", "409", "事件或分页游标已失效", "是", "重新拉取快照"],
        ["DEPENDENCY_NOT_MET", "409", "前置任务未通过", "是", "等待或跳转阻塞源"],
        ["DEPENDENCY_CYCLE", "422", "依赖关系形成环", "否", "修正依赖"],
        ["PERMISSION_DENIED", "403", "主体无权访问该资源或动作", "否", "升级或提示"],
        ["DATA_POLICY_DENIED", "403", "资料等级不允许发送到目标端点", "否", "更换端点或降级数据等级"],
        ["BUDGET_EXCEEDED", "402", "项目预算已用尽或预测将超限", "否", "请求 CEO 追加预算"],
        ["RATE_LIMITED", "429", "接口调用频率超限", "是", "退避重试"],
        ["VALIDATION_FAILED", "422", "请求体字段校验失败", "否", "定位到字段"],
        ["NOT_FOUND", "404", "资源不存在或对当前主体不可见", "否", "返回列表"],
        ["CONFLICT", "409", "通用状态冲突", "视情况", "重读后重试"],
        ["INTERNAL_ERROR", "500", "未归类内部错误", "是", "展示 correlation_id"],
        ["LAB_NOT_AVAILABLE", "409", "该实验室能力尚未接入或处于阻塞状态", "否", "在地图标记待接入并显示缺口"],
        ["INTEGRITY_VIOLATION", "403", "违反研究诚信控制", "否", "记录并拒绝，提示改派复核人"],
        ["MEMORY_SCOPE_DENIED", "403", "越出该主体的记忆可见范围", "否", "缩小召回范围"],
        ["MEMORY_SOURCE_REQUIRED", "422", "写入记忆缺少可核验来源", "否", "补充 source_refs 后重写"],
        ["MEMORY_CONFLICT", "409", "存在未处理的冲突记忆条目", "否", "先处理冲突再写入"],
        ["NO_CAPABLE_AGENT", "409", "无匹配能力的可用岗位智能体", "否", "阻塞任务，补充能力岗位或调整任务拆解"],
        ["DISPATCH_REJECTED", "409", "独立性约束拒绝指派", "否", "扩大候选池或人工改派"],
        ["TOOL_VERSION_STALE", "409", "工具版本与运行记录不匹配", "否", "按登记版本重跑并重验"],
    ],
    [5, 1, 5, 2, 5])

b.h1("契约测试要求")
b.li([
    "每个端点至少有正常路径、权限拒绝、越权字段三条用例。",
    "状态迁移接口必须有 409 REVISION_CONFLICT 用例、非法目标状态用例、幂等重放用例。",
    "SSE 接口必须有用例覆盖：重复事件、断线重连、游标失效、事件乱序到达。",
    "事件目录中的每个事件类型必须有至少一个产生它的用例，否则该事件视为死契约。",
    "错误码表中的每个错误码必须有至少一个触发它的用例。",
])

# ============================================================
# 端点契约附录 —— 逐端点的请求与响应字段表
# ============================================================
import _api_schemas as _api

b.h1("端点契约附录")
b.p("本章为端点目录中全部 84 个端点逐个给出请求字段与响应字段，是生成 openapi.yaml 的直接依据。"
    "字段表与端点目录一一对应，路径、方法、权限完全一致；本表未出现的字段视为不存在，"
    "实现不得自行扩展字段，也不得删减已登记字段。")
b.note(_api.ENV + "。所有响应均包在该信封内，表中所列字段位于 data 之下。")
b.note("字段的持久化落点、类型与约束见 13 数据模型与部署配置。本章字段名与 13 的列名一致，"
       "端点新增或改字段须同时改 13 的表结构与本章的字段表；"
       "表结构变更走迁移脚本，破坏性变更先改本章再改迁移，顺序反了视为契约违规。")

b.h2("通用字段约定")
b.table(
    ["约定项", "位置", "类型", "必填", "说明"],
    [
        ["Idempotency-Key", "请求头", "string", "写操作强烈建议", "不超过 128 字符，作用域与规则见「幂等键」节"],
        ["expected_revision", "请求体或查询参数", "integer", "状态迁移类必填", "资源当前 revision，不匹配返回 409 REVISION_CONFLICT"],
        ["cursor", "查询参数", "string", "否", "不透明分页游标，取自上次响应 meta.next_cursor"],
        ["limit", "查询参数", "integer", "否", "单页条数，默认 50，上限 200"],
        ["schema_version", "响应 meta", "integer", "是", "响应结构版本，当前为 1"],
        ["correlation_id", "响应 meta", "string", "是", "链路追踪标识，错误时一并回显"],
        ["next_cursor", "响应 meta", "string 或 null", "是", "还有下一页时给出游标，无更多时为 null"],
        ["server_time", "响应 meta", "string", "是", "服务端 ISO 8601 时间戳"],
    ],
    [3, 2.4, 1.6, 2.4, 6.6])
b.li([
    "请求体字段一律使用 snake_case；布尔值用 true 与 false，缺省字段不出现在请求体中。",
    "时间字段一律 ISO 8601 带时区偏移，存储统一为 UTC。",
    "标识符字段以类型前缀加短标识构成，如 p_、t_、run_、mem_、evt_，不可解析其内部结构。",
    "所有枚举字段的取值集合在 06 其他章节或对应文档中定义，此处只给出取值域。",
])

for _grp, _items in _api.GROUPS:
    b.h2(_grp)
    for _it in _items:
        b.h3(_it["path"])
        if _it.get("note"):
            b.note(_it["note"])
        _req = _it.get("req")
        if _req:
            b.p("请求字段：")
            b.table(
                ["字段", "类型", "必填", "约束"],
                [[f, t, r, c] for (f, t, r, c) in _req],
                [4, 2.6, 1.4, 8])
        else:
            b.p("请求字段：无请求体；仅接受通用约定中的请求头与查询参数。")
        b.p("响应字段（位于 data 之下）：")
        b.table(
            ["字段", "类型", "必填", "约束"],
            [[f, t, r, c] for (f, t, r, c) in _it["resp"]],
            [4, 2.6, 1.4, 8])

b.h1("附录覆盖核对")
b.p("本章覆盖端点目录全部 84 个端点。响应字段表 84 张，逐端点一张；"
    "请求字段表 57 张，对应有请求体的端点，无请求体的端点不单独成表而以固定句式说明。"
    "新增或修改端点时，端点目录与本章必须同时修改，CI 中的契约测试同时校验两处一致。")

b.save("06-api-and-event-contract.docx")
print("saved 06")
