# -*- coding: utf-8 -*-
"""容差登记表。

08 文档第三章规定：容差值在立项时登记，随需求版本冻结；复核人按登记值
判定，未登记的项一律视为未通过。

此前平台只有 AcceptanceCriterion.tolerance_ref 一个引用字段，指向的
「容差登记表」在代码里根本不存在 —— 验收标准里的容差数字全是模型自己
写的，写错也没人拦。真实后果：模型写过一条 expected 说「15% 相对容差」、
procedure 却写「<= 0.1」的验收标准，平台照单冻结，等到复核阶段这条标准
根本无法判定。

这里把登记表落地成代码里的单一事实源：

- 容差项集中登记，取值来自 08 文档第三章的首单建议值。
- 需求理解时把登记值注入提示词，要求模型引用登记项而不是自己造数字。
- 冻结时把登记表写进需求版本的 constraints，验收项带 tolerance_ref 落库，
  复核阶段按登记值判定。
- 验收标准文本里出现的容差数值与登记值不符时判不合规，不冻结。

登记表是代码常量而不是数据库表：新增表会动模型表清单，而模型表的
表数与字段数是契约门禁的一部分（见 tests/test_contract_gate.py）。
"""
from __future__ import annotations

import re
from typing import Any

# 容差项登记表。键名即 tolerance_ref 的取值。
# 「首单建议值」一列来自 08 文档第三章的容差登记表。
TOLERANCE_REGISTRY: dict[str, dict[str, Any]] = {
    "repro_level": {
        "label": "复现级别",
        "value": "L1 / L2 / L3",
        "suggested": "参考信号 L1，误码率 L2，曲线对比 L3",
        "owner": "总部项目经理",
    },
    "confidence_level": {
        "label": "置信水平",
        "value": 0.99,
        "suggested": "99%",
        "owner": "总部项目经理",
        "percent_form": True,
    },
    "abs_floor": {
        "label": "绝对容差下限",
        "value": 1e-4,
        "suggested": "1e-4",
        "owner": "质量验证与交付部",
        "percent_form": False,
    },
    "relative_tolerance": {
        "label": "相对容差",
        "value": 0.15,
        "suggested": "0.15",
        "owner": "质量验证与交付部",
        "percent_form": True,
    },
    "numeric_threshold": {
        "label": "数值末位阈值",
        "value": 1e-9,
        "suggested": "1e-9",
        "owner": "工具平台部",
        "percent_form": False,
    },
    "repeat_sampling": {
        "label": "重复采样次数",
        "value": 5,
        "suggested": "5",
        "owner": "质量验证与交付部",
        "percent_form": False,
    },
}

# 默认用于误码率一类相对量判定的容差项。
DEFAULT_TOLERANCE_REF = "relative_tolerance"


def registry_payload() -> dict[str, Any]:
    """登记表快照，写进需求版本的 constraints。"""
    return {k: dict(v) for k, v in TOLERANCE_REGISTRY.items()}


def tolerance_value(ref: str | None) -> Any:
    """取登记项的值。未知登记项返回 None。"""
    item = TOLERANCE_REGISTRY.get(ref or "")
    return item.get("value") if item else None


def describe_for_prompt() -> str:
    """给模型看的登记表说明。

    写清楚「引用登记项，不要自己造数字」—— 模型自己写的容差数字既可能
    与登记值冲突，又可能根本没登记。
    """
    lines = ["平台已登记的容差项（引用登记项名，不要自己另定数值）："]
    for key, item in TOLERANCE_REGISTRY.items():
        lines.append("  %s：%s = %s（登记人 %s）"
                     % (key, item["label"], item["suggested"], item["owner"]))
    lines.append("验收标准的 tolerance_ref 字段填上面的登记项名；"
                 "expected 与 procedure 里写容差数值时只能用这些登记值，"
                 "不要写登记表以外的其他阈值。")
    lines.append("例：\"expected\": \"实测误码率落在理论值 15% 相对容差内\"，"
                 "\"procedure\": \"检查相对偏差 <= 0.15\"，"
                 "\"tolerance_ref\": \"relative_tolerance\"。")
    return "\n".join(lines)


# 文本里可能出现的容差数值：百分数写法与小数比较式。
_PERCENT_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
_DECIMAL_CMP_RE = re.compile(r"(?:<=|>=|<|>|≤|≥)\s*(\d*\.?\d+(?:e[-+]?\d+)?)", re.I)

# 容差语境关键词。只有出现在这些词附近的比较阈值才是容差 ——
# 「每点至少发送 1e6 比特」「累计 100 个错误比特」是样本量，
# 不是容差，不能拿它们去卡登记表。
#
# 「一致」不在此列：它太泛 ——「与停止判据一致」「表头与约定一致」
# 都会把一句纯流程描述变成容差语境，进而把句里的计数阈值
# 错当成容差查表。
_TOLERANCE_CONTEXT = (
    "容差", "偏差", "相对", "绝对", "阈值", "公差", "误差", "误差线",
    "tolerance", "threshold",
)

# 比较式左侧的量词 —— 判定这个阈值到底是容差还是计数。
#
# 真实事故：模型把 CEO 指令里的采样规则写成比较式
# 「bits_transmitted >= 1e6」「errors >= 100」，句级语境判断拦不住
# （句子里有「一致」「阈值」这类词），只能靠左侧量词区分：
# 左边是误差/偏差量 → 容差，左边是计数/样本量 → 不是容差。
_TOLERANCE_UNIT_HINTS = (
    "rel", "abs", "err", "dev", "diff", "delta", "bias", "vari",
    "相对", "绝对", "偏差", "误差", "差值", "公差",
)

# 计数类量词。左侧量词是这些词时，这个比较阈值是计数不是容差 ——
# 「error_count」「errors」「bits_transmitted」是错误个数与比特数，
# 「sample_size」是样本量，都不是偏差值。
#
# 按词元匹配而不是子串匹配：子串匹配下 "tolerance" 里藏着 "len"，
# 容差词本身会被误判成计数词。
_COUNT_UNIT_HINTS = (
    "count", "num", "size", "bits", "errors", "sample", "repeat",
    "iter", "row", "seed", "len", "length",
)

# 中文计数词。按子串匹配 —— 中文没有词边界。
_COUNT_UNIT_HINTS_CN = (
    "比特", "错误", "次数", "样本", "行数", "条数", "数量", "个数",
)


def _count_operand_tokens(left: str) -> list[str]:
    """取左侧里的英文词元。标识符按非字母数字切开。"""
    return [t.lower() for t in re.split(r"[^a-zA-Z0-9]+", left) if t]


def _is_count_operand(left: str) -> bool:
    """左侧量词是否是计数类（样本量、错误数、次数）。"""
    tokens = _count_operand_tokens(left)
    for token in tokens:
        for hint in _COUNT_UNIT_HINTS:
            if token == hint or (len(hint) >= 3 and token.startswith(hint)):
                return True
    lowered = left.lower()
    return any(hint in lowered for hint in _COUNT_UNIT_HINTS_CN)

# 中文左侧取多长的窗口来判量词。
_CN_LEFT_WINDOW = 10


def _numeric_forms(value: Any, percent_form: bool = True) -> set[float]:
    """一个登记值在文本里可能出现的所有数值写法。

    0.15 既可能写「0.15」，也可能写「15%」。两者都算合法写法。
    绝对量（如 1e-4）没有百分数写法 ——「1e-4%」不是它的表述方式，
    把 1e-4 换成 1e-2 只会在白名单里多出一批伪合法值。
    """
    forms: set[float] = set()
    if isinstance(value, bool):
        return forms
    if isinstance(value, (int, float)):
        forms.add(float(value))
        if percent_form:
            forms.add(float(value) * 100.0)
        return forms
    if isinstance(value, str):
        try:
            forms.add(float(value))
        except ValueError:
            pass
    return forms


# 平凡边界。全等与全不等没有容差可谈，不该被登记表拦下。
_TRIVIAL_BOUNDS = (0.0, 1.0)


def allowed_numeric_forms() -> set[float]:
    """所有登记项的合法数值写法。"""
    allowed: set[float] = set()
    for item in TOLERANCE_REGISTRY.values():
        allowed |= _numeric_forms(item.get("value"),
                                  bool(item.get("percent_form", True)))
    allowed |= set(_TRIVIAL_BOUNDS)
    allowed |= {b * 100.0 for b in _TRIVIAL_BOUNDS}
    return allowed


def _segments(text: str) -> list[str]:
    """按标点切成小句，用来定位容差语境。

    小数点不能直接当分隔符 —— 「0.1」会被切成两半，
    比较式就永远匹配不上。先把小数点保护起来再切。
    """
    protected = re.sub(r"(?<=\d)\.(?=\d)", "\x00", text)
    parts = re.split(r"[；;。.\n，,、（）()\[\]【】]|(?<=\d)\s+(?=[，。；])",
                     protected)
    return [p.replace("\x00", ".").strip() for p in parts if p.strip()]


def _has_tolerance_context(segment: str) -> bool:
    lowered = segment.lower()
    return any(keyword in lowered for keyword in _TOLERANCE_CONTEXT)


def _left_operand(segment: str, match_start: int) -> str:
    """取比较式左侧的量词文本。

    左侧决定这个数字是什么量：偏差值是容差，错误个数是计数。
    """
    left = segment[:match_start]
    # 去掉末尾的运算符、括号与「检查/确认/验证」这类动词尾巴。
    left = re.sub(r"[<>=≤≥约小于不大于超过至少不小于]+$", "", left)
    left = left.strip("()（）[]【】 \t:：,，.。")
    # 取最后一个词/短语的尾巴。
    tokens = re.split(r"[\s/、，,;；:：]+", left)
    return (tokens[-1] if tokens else "")


def _is_count_operand(left: str) -> bool:
    """左侧量词是否是计数类（样本量、错误数、次数）。"""
    lowered = left.lower()
    return any(hint in lowered for hint in _COUNT_UNIT_HINTS)


def _is_tolerance_operand(left: str) -> bool:
    """左侧量词是否是容差类（偏差、误差、相对差）。

    只在需要区分「计数 vs 容差」时用作辅助判据。
    """
    lowered = left.lower()
    return any(hint in lowered for hint in _TOLERANCE_UNIT_HINTS)


def _cmp_matches(text: str) -> list[tuple[str, int, str]]:
    """返回 [(数值文本, 在 text 中的起点, 左侧量词)]。"""
    out: list[tuple[str, int, str]] = []
    for m in _DECIMAL_CMP_RE.finditer(text):
        out.append((m.group(1), m.start(1), _left_operand(text, m.start())))
    return out


def check_criterion_consistency(criterion: dict[str, Any]) -> list[str]:
    """检查一条验收标准里的数值是否与登记表一致。

    返回不一致的说明列表，空列表表示一致。

    判定分两层：

    - 百分数：验收语境里几乎总是容差，一律查表。
    - 比较阈值：要同时满足「句子里有容差语境」且「比较式左侧是容差量」。

    只看句级语境会误报：真实事故是模型把 CEO 指令里的采样规则写成
    「bits_transmitted >= 1e6」「errors >= 100」，句子因为出现「阈值」
    「一致」被判成容差语境，于是 1e6 和 100 被当成容差查表。
    左侧量词能区分二者 —— 左边是误差量才查表，左边是计数不算。
    """
    problems: list[str] = []
    allowed = allowed_numeric_forms()
    expected = str(criterion.get("expected") or "")
    procedure = str(criterion.get("procedure") or "")
    text = "%s %s" % (expected, procedure)
    if not text.strip():
        return problems

    for raw in _PERCENT_RE.findall(text):
        try:
            number = float(raw)
        except ValueError:
            continue
        if not any(abs(number - a) < 1e-9 for a in allowed):
            problems.append("百分数 %s%% 不在容差登记表内" % raw)

    for segment in _segments(text):
        if not _has_tolerance_context(segment):
            continue
        for raw, _pos, left in _cmp_matches(segment):
            # 左侧明确是计数 —— 样本量、错误数、重复次数，不是容差。
            if _is_count_operand(left):
                continue
            # 其余情况都查表。左侧量词不明时（比值、误差比、相对量）
            # 宁可多报一次让模型改写，也不放过真正写错的容差 ——
            # 「ber_measured / ber_theory <= 0.1」这类比值写法必须拦住。
            try:
                number = float(raw)
            except ValueError:
                continue
            if not any(abs(number - a) < 1e-12 for a in allowed):
                problems.append("比较阈值 %s 不在容差登记表内" % raw)

    return problems


def check_criteria(criteria: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """批量检查验收标准。返回 [{index, criterion_key, problems}]。"""
    findings: list[dict[str, Any]] = []
    for index, criterion in enumerate(criteria):
        if not isinstance(criterion, dict):
            continue
        problems = check_criterion_consistency(criterion)
        if problems:
            findings.append({
                "index": index,
                "criterion_key": str(criterion.get("criterion_key") or ""),
                "problems": problems,
            })
    return findings


__all__ = ["DEFAULT_TOLERANCE_REF", "TOLERANCE_REGISTRY",
           "allowed_numeric_forms", "check_criterion_consistency",
           "check_criteria", "describe_for_prompt", "registry_payload",
           "tolerance_value"]
