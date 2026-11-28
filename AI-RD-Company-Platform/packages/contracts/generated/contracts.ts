// 由 build_contracts.py 自动生成，勿手工编辑。
// 来源: AI-RD-Company-Development-Kit/06-api-and-event-contract.docx

export interface ApiError {
  code: string;
  message: string;
  details?: Record<string, unknown>;
}

export interface EventEnvelope {
  type: string;
  occurred_at: string;
  actor_id: string;
  project_id?: string;
  payload: Record<string, unknown>;
}

export interface ErrorCode {
  code: string;
  http: number;
  meaning: string;
  retryable: string;
  ui_action: string;
}

export type EventType =
  | 'project.created'
  | 'project.status_changed'
  | 'project.paused'
  | 'project.budget_exceeded'
  | 'direction.submitted'
  | 'direction.analyzed'
  | 'direction.clarification_requested'
  | 'direction.clarification_answered'
  | 'requirement.frozen'
  | 'requirement.change_requested'
  | 'task.created'
  | 'task.transitioned'
  | 'task.blocked'
  | 'task.assigned'
  | 'task.review_requested'
  | 'task.review_failed'
  | 'task.accepted'
  | 'run.started'
  | 'run.completed'
  | 'run.failed'
  | 'run.timeout'
  | 'run.cancelled'
  | 'evidence.recorded'
  | 'artifact.versioned'
  | 'meeting.started'
  | 'meeting.round_completed'
  | 'meeting.decision_recorded'
  | 'meeting.action_item_confirmed'
  | 'meeting.cancelled'
  | 'agent.model_invoked'
  | 'agent.model_degraded'
  | 'agent.memory_written'
  | 'agent.memory_recalled'
  | 'agent.memory_corrected'
  | 'agent.memory_retracted'
  | 'scheduler.task_dispatched'
  | 'scheduler.dispatch_blocked'
  | 'scheduler.capability_matched'
  | 'scheduler.agent_overloaded'
  | 'tool.spec_updated'
  | 'release.candidate_created'
  | 'release.verification_recorded'
  | 'release.ready'
  | 'release.signed_off'
  | 'release.rejected'
  | 'tool.availability_changed'
  | 'lab.registered'
  | 'lab.activation_verified'
  | 'integrity.violation_detected'
  | 'policy.access_revoked'
;

export const ERROR_CODES: ErrorCode[] = [
  {
    "code": "MODEL_NOT_CONFIGURED",
    "http": 409,
    "meaning": "该岗位无可用模型配置",
    "retryable": "否",
    "ui_action": "提示管理员配置模型，升级给主管"
  },
  {
    "code": "MODEL_POLICY_DENIED",
    "http": 403,
    "meaning": "模型端点不接收该数据等级",
    "retryable": "否",
    "ui_action": "升级给平台管理员"
  },
  {
    "code": "MODEL_RATE_LIMITED",
    "http": 429,
    "meaning": "外部模型限流",
    "retryable": "是",
    "ui_action": "按退避自动重试"
  },
  {
    "code": "MODEL_SCHEMA_INVALID",
    "http": 422,
    "meaning": "模型输出不符合 schema，修复次数已用尽",
    "retryable": "否",
    "ui_action": "升级给主管"
  },
  {
    "code": "MODEL_TIMEOUT",
    "http": 504,
    "meaning": "模型调用超时",
    "retryable": "是",
    "ui_action": "重试，超过上限后升级"
  },
  {
    "code": "TOOL_TIMEOUT",
    "http": 504,
    "meaning": "工具执行超时",
    "retryable": "是",
    "ui_action": "重试，超过上限后升级"
  },
  {
    "code": "TOOL_FAILED",
    "http": 200,
    "meaning": "工具以非零退出码结束，body 记录退出原因",
    "retryable": "视情况",
    "ui_action": "任务进入返工"
  },
  {
    "code": "TOOL_NOT_REGISTERED",
    "http": 400,
    "meaning": "工具未注册或未接入",
    "retryable": "否",
    "ui_action": "在地图标记待接入"
  },
  {
    "code": "TOOL_INPUT_INVALID",
    "http": 422,
    "meaning": "工具输入不符合 schema",
    "retryable": "否",
    "ui_action": "退回执行者修正"
  },
  {
    "code": "TOOL_PERMISSION_DENIED",
    "http": 403,
    "meaning": "工具无权访问指定输入或路径",
    "retryable": "否",
    "ui_action": "升级给平台管理员"
  },
  {
    "code": "ARTIFACT_MISSING",
    "http": 404,
    "meaning": "产物或版本不存在或不可见",
    "retryable": "否",
    "ui_action": "刷新清单"
  },
  {
    "code": "ARTIFACT_HASH_MISMATCH",
    "http": 422,
    "meaning": "产物哈希与登记值不符",
    "retryable": "否",
    "ui_action": "标记交付包失效，重新生成"
  },
  {
    "code": "REVIEW_REQUIRED",
    "http": 409,
    "meaning": "该操作需要先通过复核",
    "retryable": "否",
    "ui_action": "跳转复核面板"
  },
  {
    "code": "REVIEW_SELF_CONFLICT",
    "http": 403,
    "meaning": "复核人不得复核自己提交的产物",
    "retryable": "否",
    "ui_action": "重新指派复核人"
  },
  {
    "code": "REVISION_CONFLICT",
    "http": 409,
    "meaning": "expected_revision 与当前值不符",
    "retryable": "否",
    "ui_action": "重读最新版本"
  },
  {
    "code": "IDEMPOTENCY_KEY_REUSED",
    "http": 422,
    "meaning": "同一幂等键配不同请求体",
    "retryable": "否",
    "ui_action": "更换幂等键"
  },
  {
    "code": "CURSOR_EXPIRED",
    "http": 409,
    "meaning": "事件或分页游标已失效",
    "retryable": "是",
    "ui_action": "重新拉取快照"
  },
  {
    "code": "DEPENDENCY_NOT_MET",
    "http": 409,
    "meaning": "前置任务未通过",
    "retryable": "是",
    "ui_action": "等待或跳转阻塞源"
  },
  {
    "code": "DEPENDENCY_CYCLE",
    "http": 422,
    "meaning": "依赖关系形成环",
    "retryable": "否",
    "ui_action": "修正依赖"
  },
  {
    "code": "PERMISSION_DENIED",
    "http": 403,
    "meaning": "主体无权访问该资源或动作",
    "retryable": "否",
    "ui_action": "升级或提示"
  },
  {
    "code": "DATA_POLICY_DENIED",
    "http": 403,
    "meaning": "资料等级不允许发送到目标端点",
    "retryable": "否",
    "ui_action": "更换端点或降级数据等级"
  },
  {
    "code": "BUDGET_EXCEEDED",
    "http": 402,
    "meaning": "项目预算已用尽或预测将超限",
    "retryable": "否",
    "ui_action": "请求 CEO 追加预算"
  },
  {
    "code": "RATE_LIMITED",
    "http": 429,
    "meaning": "接口调用频率超限",
    "retryable": "是",
    "ui_action": "退避重试"
  },
  {
    "code": "VALIDATION_FAILED",
    "http": 422,
    "meaning": "请求体字段校验失败",
    "retryable": "否",
    "ui_action": "定位到字段"
  },
  {
    "code": "NOT_FOUND",
    "http": 404,
    "meaning": "资源不存在或对当前主体不可见",
    "retryable": "否",
    "ui_action": "返回列表"
  },
  {
    "code": "CONFLICT",
    "http": 409,
    "meaning": "通用状态冲突",
    "retryable": "视情况",
    "ui_action": "重读后重试"
  },
  {
    "code": "INTERNAL_ERROR",
    "http": 500,
    "meaning": "未归类内部错误",
    "retryable": "是",
    "ui_action": "展示 correlation_id"
  },
  {
    "code": "LAB_NOT_AVAILABLE",
    "http": 409,
    "meaning": "该实验室能力尚未接入或处于阻塞状态",
    "retryable": "否",
    "ui_action": "在地图标记待接入并显示缺口"
  },
  {
    "code": "INTEGRITY_VIOLATION",
    "http": 403,
    "meaning": "违反研究诚信控制",
    "retryable": "否",
    "ui_action": "记录并拒绝，提示改派复核人"
  },
  {
    "code": "MEMORY_SCOPE_DENIED",
    "http": 403,
    "meaning": "越出该主体的记忆可见范围",
    "retryable": "否",
    "ui_action": "缩小召回范围"
  },
  {
    "code": "MEMORY_SOURCE_REQUIRED",
    "http": 422,
    "meaning": "写入记忆缺少可核验来源",
    "retryable": "否",
    "ui_action": "补充 source_refs 后重写"
  },
  {
    "code": "MEMORY_CONFLICT",
    "http": 409,
    "meaning": "存在未处理的冲突记忆条目",
    "retryable": "否",
    "ui_action": "先处理冲突再写入"
  },
  {
    "code": "NO_CAPABLE_AGENT",
    "http": 409,
    "meaning": "无匹配能力的可用岗位智能体",
    "retryable": "否",
    "ui_action": "阻塞任务，补充能力岗位或调整任务拆解"
  },
  {
    "code": "DISPATCH_REJECTED",
    "http": 409,
    "meaning": "独立性约束拒绝指派",
    "retryable": "否",
    "ui_action": "扩大候选池或人工改派"
  },
  {
    "code": "TOOL_VERSION_STALE",
    "http": 409,
    "meaning": "工具版本与运行记录不匹配",
    "retryable": "否",
    "ui_action": "按登记版本重跑并重验"
  }
];

export interface EndpointMeta {
  method: string;
  path: string;
  group: string;
  summary: string;
  permission: string;
}

export const ENDPOINTS: EndpointMeta[] = [
  {
    "method": "POST",
    "path": "/v1/projects",
    "group": "项目与指令",
    "summary": "创建项目",
    "permission": "ceo"
  },
  {
    "method": "GET",
    "path": "/v1/projects",
    "group": "项目与指令",
    "summary": "项目列表，支持筛选与分页",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}",
    "group": "项目与指令",
    "summary": "项目详情",
    "permission": "member"
  },
  {
    "method": "PATCH",
    "path": "/v1/projects/{id}",
    "group": "项目与指令",
    "summary": "更新项目元数据与预算",
    "permission": "ceo"
  },
  {
    "method": "POST",
    "path": "/v1/projects/{id}/directions",
    "group": "项目与指令",
    "summary": "提交 CEO 指令及附件引用",
    "permission": "ceo"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/directions",
    "group": "项目与指令",
    "summary": "指令历史",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/directions/{id}",
    "group": "项目与指令",
    "summary": "指令详情与意图分析结果",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/directions/{id}/clarifications",
    "group": "项目与指令",
    "summary": "待澄清事项清单",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/directions/{id}/clarifications/{qid}/answer",
    "group": "项目与指令",
    "summary": "CEO 答复澄清问题",
    "permission": "ceo"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/snapshot",
    "group": "项目与指令",
    "summary": "项目状态快照、任务摘要与事件游标",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/events",
    "group": "项目与指令",
    "summary": "SSE 增量事件订阅",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/timeline",
    "group": "项目与指令",
    "summary": "项目活动时间线",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/dependencies",
    "group": "项目与指令",
    "summary": "跨项目依赖图",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/projects/{id}/status",
    "group": "项目与指令",
    "summary": "项目状态迁移",
    "permission": "ceo"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/milestones",
    "group": "项目与指令",
    "summary": "里程碑与截止条件",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/disciplines",
    "group": "项目与指令",
    "summary": "学科范围登记表，含研究增量与接入顺序",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/disciplines/{code}",
    "group": "项目与指令",
    "summary": "单个学科的完整登记",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/requirements",
    "group": "需求 任务与验收",
    "summary": "需求版本列表",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/projects/{id}/requirements",
    "group": "需求 任务与验收",
    "summary": "冻结新需求版本",
    "permission": "pm"
  },
  {
    "method": "GET",
    "path": "/v1/requirements/{id}",
    "group": "需求 任务与验收",
    "summary": "需求版本详情与差异",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/requirements/{id}/diff",
    "group": "需求 任务与验收",
    "summary": "与基线版本的差异",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/requirements/{id}/approvals",
    "group": "需求 任务与验收",
    "summary": "申请变更审批",
    "permission": "supervisor"
  },
  {
    "method": "GET",
    "path": "/v1/requirements/{id}/approvals",
    "group": "需求 任务与验收",
    "summary": "审批记录",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/criteria",
    "group": "需求 任务与验收",
    "summary": "验收矩阵",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/criteria/{cid}",
    "group": "需求 任务与验收",
    "summary": "单项验收条件详情与结果",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/projects/{id}/tasks",
    "group": "需求 任务与验收",
    "summary": "任务列表，支持状态与负责人筛选",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/projects/{id}/tasks",
    "group": "需求 任务与验收",
    "summary": "创建任务",
    "permission": "pm"
  },
  {
    "method": "GET",
    "path": "/v1/tasks/{id}",
    "group": "需求 任务与验收",
    "summary": "任务详情",
    "permission": "member"
  },
  {
    "method": "PATCH",
    "path": "/v1/tasks/{id}",
    "group": "需求 任务与验收",
    "summary": "修改任务范围、负责人、优先级",
    "permission": "supervisor"
  },
  {
    "method": "POST",
    "path": "/v1/tasks/{id}/transitions",
    "group": "需求 任务与验收",
    "summary": "受控状态变更",
    "permission": "按状态判定"
  },
  {
    "method": "GET",
    "path": "/v1/tasks/{id}/dependencies",
    "group": "需求 任务与验收",
    "summary": "前置与后继任务",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/tasks/{id}/runs",
    "group": "需求 任务与验收",
    "summary": "该任务的全部运行记录",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/tasks/{id}/history",
    "group": "需求 任务与验收",
    "summary": "可重放的状态历史",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/jobs/{id}/lease",
    "group": "运行 证据与产物",
    "summary": "Worker 领取作业并取得租约代次",
    "permission": "service"
  },
  {
    "method": "POST",
    "path": "/v1/jobs/{id}/lease/renew",
    "group": "运行 证据与产物",
    "summary": "续租",
    "permission": "service"
  },
  {
    "method": "POST",
    "path": "/v1/jobs/{id}/cancel",
    "group": "运行 证据与产物",
    "summary": "人工取消或抢占作业，作废当前租约",
    "permission": "ceo"
  },
  {
    "method": "POST",
    "path": "/v1/jobs/reclaim",
    "group": "运行 证据与产物",
    "summary": "回收超时租约，作业回队",
    "permission": "service"
  },
  {
    "method": "POST",
    "path": "/v1/runs",
    "group": "运行 证据与产物",
    "summary": "提交运行结果",
    "permission": "service"
  },
  {
    "method": "GET",
    "path": "/v1/runs/{id}",
    "group": "运行 证据与产物",
    "summary": "运行详情",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/runs/{id}/logs",
    "group": "运行 证据与产物",
    "summary": "运行日志",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/runs/{id}/evidence",
    "group": "运行 证据与产物",
    "summary": "运行关联证据",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/tools",
    "group": "运行 证据与产物",
    "summary": "已注册工具与能力清单",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/tools/{id}",
    "group": "运行 证据与产物",
    "summary": "工具规格详情",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/labs",
    "group": "运行 证据与产物",
    "summary": "实验室能力与接入状态",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/labs/{id}",
    "group": "运行 证据与产物",
    "summary": "单个实验室能力详情与缺口说明",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/labs/{id}/activation",
    "group": "运行 证据与产物",
    "summary": "该能力的准入条件与最近验证记录",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/labs/{id}/activation/verify",
    "group": "运行 证据与产物",
    "summary": "执行准入验证并更新接入状态",
    "permission": "qa"
  },
  {
    "method": "GET",
    "path": "/v1/artifacts",
    "group": "运行 证据与产物",
    "summary": "产物列表",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/artifacts/{id}",
    "group": "运行 证据与产物",
    "summary": "产物版本详情",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/artifacts/{id}/download",
    "group": "运行 证据与产物",
    "summary": "发放短有效期下载凭据",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/downloads",
    "group": "运行 证据与产物",
    "summary": "凭据兑换下载内容",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/tasks/{id}/reviews",
    "group": "复核 会议与知识",
    "summary": "登记复核结论",
    "permission": "reviewer"
  },
  {
    "method": "GET",
    "path": "/v1/tasks/{id}/reviews",
    "group": "复核 会议与知识",
    "summary": "复核历史",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/reviews/{id}",
    "group": "复核 会议与知识",
    "summary": "复核详情",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/threads",
    "group": "复核 会议与知识",
    "summary": "会话列表",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/threads",
    "group": "复核 会议与知识",
    "summary": "创建会话",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/threads/{id}/messages",
    "group": "复核 会议与知识",
    "summary": "发送消息",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/meetings",
    "group": "复核 会议与知识",
    "summary": "发起异步会议",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/meetings/{id}",
    "group": "复核 会议与知识",
    "summary": "会议详情与逐轮发言",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/meetings/{id}/rounds",
    "group": "复核 会议与知识",
    "summary": "提交一轮发言、决议与行动项",
    "permission": "participant"
  },
  {
    "method": "POST",
    "path": "/v1/meetings/{id}/cancel",
    "group": "复核 会议与知识",
    "summary": "取消会议",
    "permission": "participant"
  },
  {
    "method": "POST",
    "path": "/v1/meetings/{id}/action-items/{aid}/confirm",
    "group": "复核 会议与知识",
    "summary": "确认行动项并派发任务",
    "permission": "participant"
  },
  {
    "method": "GET",
    "path": "/v1/sources",
    "group": "复核 会议与知识",
    "summary": "资料检索",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/sources/{id}",
    "group": "复核 会议与知识",
    "summary": "资料详情与引用定位",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/agents/{id}/memory",
    "group": "复核 会议与知识",
    "summary": "该智能体可见的记忆条目",
    "permission": "self_or_supervisor"
  },
  {
    "method": "GET",
    "path": "/v1/agents/{id}/timeline",
    "group": "复核 会议与知识",
    "summary": "模型调用、任务、会议、记忆变更摘要",
    "permission": "self_or_supervisor"
  },
  {
    "method": "POST",
    "path": "/v1/agents/{id}/memory",
    "group": "记忆",
    "summary": "写入记忆条目",
    "permission": "self_or_supervisor"
  },
  {
    "method": "GET",
    "path": "/v1/agents/{id}/memory/search",
    "group": "记忆",
    "summary": "召回记忆条目",
    "permission": "self_or_supervisor"
  },
  {
    "method": "GET",
    "path": "/v1/memory/{id}",
    "group": "记忆",
    "summary": "记忆条目详情与来源",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/memory/{id}/correct",
    "group": "记忆",
    "summary": "人工纠正并生成新版本",
    "permission": "self_or_supervisor"
  },
  {
    "method": "POST",
    "path": "/v1/memory/{id}/retract",
    "group": "记忆",
    "summary": "撤回并标记失效",
    "permission": "self_or_supervisor"
  },
  {
    "method": "GET",
    "path": "/v1/knowledge/sources",
    "group": "记忆",
    "summary": "共享知识库检索",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/releases",
    "group": "交付 签收与审计",
    "summary": "创建发布候选并冻结版本",
    "permission": "qa"
  },
  {
    "method": "GET",
    "path": "/v1/releases/{id}",
    "group": "交付 签收与审计",
    "summary": "发布详情与清单",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/releases/{id}/bundle",
    "group": "交付 签收与审计",
    "summary": "获取交付包",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/releases/{id}/verify",
    "group": "交付 签收与审计",
    "summary": "登记成品包复验结果",
    "permission": "qa"
  },
  {
    "method": "POST",
    "path": "/v1/releases/{id}/signoff",
    "group": "交付 签收与审计",
    "summary": "CEO 签收冻结版本",
    "permission": "ceo"
  },
  {
    "method": "GET",
    "path": "/v1/audit",
    "group": "交付 签收与审计",
    "summary": "审计查询与导出",
    "permission": "auditor"
  },
  {
    "method": "GET",
    "path": "/v1/agents",
    "group": "交付 签收与审计",
    "summary": "人员与岗位列表",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/agents/{id}",
    "group": "交付 签收与审计",
    "summary": "身份、岗位、上级、模型配置摘要",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/scheduler/queue",
    "group": "调度与工具",
    "summary": "调度队列视图",
    "permission": "member"
  },
  {
    "method": "POST",
    "path": "/v1/tasks/{id}/dispatch",
    "group": "调度与工具",
    "summary": "人工改派",
    "permission": "supervisor"
  },
  {
    "method": "GET",
    "path": "/v1/agents/{id}/profile",
    "group": "调度与工具",
    "summary": "岗位能力画像",
    "permission": "member"
  },
  {
    "method": "GET",
    "path": "/v1/tools/{id}/spec",
    "group": "调度与工具",
    "summary": "工具规格完整字段",
    "permission": "member"
  }
];
