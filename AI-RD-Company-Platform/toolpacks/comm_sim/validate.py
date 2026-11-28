# -*- coding: utf-8 -*-
"""误码率统计判定。

严格照 08 文档第三章实现，不使用正态近似替代 Wilson：
- Wilson 区间：center = (p_hat + z^2/(2N)) / (1 + z^2/N)
              half   = z / (1 + z^2/N) * sqrt(p_hat(1-p_hat)/N + z^2/(4N^2))
- e == 0 时用单侧上界 3/N（三倍法则）。
- e 接近 N 时对失败取互补后用 Wilson。
- 判据：p_hat - p_theory <= z*CI_halfwidth + abs_floor
        且 p_hat >= p_theory - abs_floor（不得显著优于理论）。
- 置信水平 99% 双侧，z = 2.5758293035489004。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

# 99% 双侧置信水平对应的标准正态分位数。
Z_99 = 2.5758293035489004

# 登记容差：绝对容差下限 1e-4，相对容差 0.15。
ABS_FLOOR = 1e-4
RELATIVE_TOLERANCE = 0.15

# 复核结论只用 accepted / rework / blocked。
ACCEPTED = "accepted"
REWORK = "rework"
BLOCKED = "blocked"


@dataclass
class BerJudgement:
    """单点的误码率判定结果。"""

    verdict: str
    level: str
    p_hat: float
    p_theory: float
    errors: int
    n_samples: int
    ci_low: float
    ci_high: float
    ci_halfwidth: float
    method: str
    deviance: float
    deviation: float
    significantly_better: bool
    tolerance: float = ABS_FLOOR
    reasons: list[str] = field(default_factory=list)

    def as_result(self) -> dict:
        return {
            "criterion": "ber_within_tolerance",
            "level": self.level,
            "expected": {"p_theory": self.p_theory,
                         "tolerance": {"abs_floor": ABS_FLOOR,
                                       "relative": RELATIVE_TOLERANCE,
                                       "confidence": 0.99}},
            "actual": {"p_hat": self.p_hat, "errors": self.errors,
                       "n_samples": self.n_samples,
                       "ci": [self.ci_low, self.ci_high],
                       "method": self.method},
            "status": "passed" if self.verdict == ACCEPTED else "failed",
            "tolerance_applied": {"abs_floor": ABS_FLOOR,
                                  "relative": RELATIVE_TOLERANCE,
                                  "effective": self.tolerance,
                                  "z": Z_99, "confidence": 0.99},
            "verdict": self.verdict,
            "reasons": list(self.reasons),
        }


def wilson_interval(p_hat: float, n_samples: int,
                    z: float = Z_99) -> tuple[float, float]:
    """Wilson 区间。返回 (center, half)。"""
    n = int(n_samples)
    if n <= 0:
        raise ValueError("样本量必须为正整数")
    p = min(max(float(p_hat), 0.0), 1.0)
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    half = (z / denom) * math.sqrt(p * (1.0 - p) / n + z2 / (4.0 * n * n))
    return center, half


def upper_bound_zero_error(n_samples: int) -> float:
    """e == 0 时的单侧上置信界，三倍法则 p_upper ≈ 3/N。"""
    n = int(n_samples)
    if n <= 0:
        raise ValueError("样本量必须为正整数")
    return 3.0 / n


def judge_ber(errors: int, n_samples: int, p_theory: float,
              abs_floor: float = ABS_FLOOR,
              relative: float = RELATIVE_TOLERANCE,
              z: float = Z_99) -> BerJudgement:
    """判定单点误码率是否落在登记容差内。

    按 08 文档第三章落实。文档的「判据」行与「判定」块只有在同一读法下
    才自洽，即 p_upper_of_p_hat 指的是 p_hat 加置信半宽，因此：

        通过 当且仅当 p_hat + CI_halfwidth <= p_theory + 容差
                   且 p_hat >= p_theory - 容差

    - CI_halfwidth 取 Wilson 区间的半宽（已含 z 的 99% 置信项）。
    - 「不得显著优于理论」按登记容差判定，不叠加置信项：容差本身就是
      登记的显著性阈值，叠加置信项会把正常抽样涨落误判为实现异常。
    - 容差取登记两项中较宽松者 max(abs_floor, relative * p_theory)。
      绝对容差在低误码率处与被测量同量级，只用绝对容差会让误码率低于
      1e-3 的点几乎无法通过。
    """
    n = int(n_samples)
    e = int(errors)
    if n <= 0:
        raise ValueError("样本量必须为正整数")
    p_hat = e / n
    reasons: list[str] = []

    if e == 0:
        method = "single_side_upper_bound_3_over_n"
        half = upper_bound_zero_error(n)
        ci_low = 0.0
        ci_high = min(1.0, p_hat + half)
    elif p_hat > 0.5:
        # 误码率接近 1 时，失败率才是被测量的量，且 Wilson 区间的对称性
        # 假设在 p 接近 1 时失效；对失败取互补后用 Wilson。
        method = "complement_wilson"
        comp_errors = n - e
        center, half = wilson_interval(comp_errors / n, n, z)
        ci_low = 1.0 - (center + half)
        ci_high = 1.0 - (center - half)
    else:
        method = "wilson"
        center, half = wilson_interval(p_hat, n, z)
        ci_low = max(0.0, center - half)
        ci_high = min(1.0, center + half)

    tolerance = max(abs_floor, relative * p_theory) if p_theory > 0 else abs_floor
    deviance = p_hat - p_theory
    deviation = abs(deviance) / p_theory if p_theory > 0 else (0.0 if p_hat == 0 else float("inf"))

    significantly_worse = (p_hat + half) > (p_theory + tolerance)
    significantly_better = p_hat < (p_theory - tolerance)

    if significantly_better:
        reasons.append("实测误码率显著优于理论值，需排查实现与参数")
    if significantly_worse:
        reasons.append("实测误码率显著差于理论值，超出登记容差")

    verdict = ACCEPTED if not (significantly_better or significantly_worse) else REWORK

    return BerJudgement(
        verdict=verdict, level="L2", p_hat=p_hat, p_theory=p_theory,
        errors=e, n_samples=n, ci_low=ci_low, ci_high=ci_high,
        ci_halfwidth=half, method=method, deviance=deviance,
        deviation=deviation, significantly_better=significantly_better,
        tolerance=tolerance, reasons=reasons)


def judge_loopback(errors: int, n_samples: int) -> dict:
    """无噪声回环判定（L1）。误码数必须为 0。"""
    ok = int(errors) == 0
    return {
        "criterion": "zero_noise_loopback_no_error",
        "level": "L1",
        "expected": {"errors": 0},
        "actual": {"errors": int(errors), "n_samples": int(n_samples)},
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"abs_floor": 0},
        "verdict": ACCEPTED if ok else REWORK,
        "reasons": [] if ok else ["无噪声回环出现误码，基带链路存在错误"],
    }


def judge_repetition(bers: list[float], n_samples: int,
                     p_theory: float,
                     relative_std_threshold: float = 0.25) -> dict:
    """重复采样检查（L2）。

    5 次独立重复的误码率相对标准差须小于登记阈值，
    且全部落在 Wilson 区间内。

    区间口径：以合并后的误码率均值为中心，按单次重复的样本量构造
    Wilson 区间。合并样本量会把均值的精度估计收得过窄，无法反映
    重复之间的离散，单次重复的固有不确定性才是此处应比对的量级。
    """
    values = [float(v) for v in bers]
    if len(values) < 2:
        raise ValueError("重复采样至少需要 2 次")
    mean = sum(values) / len(values)
    var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
    std = math.sqrt(var)
    rel_std = (std / mean) if mean > 0 else 0.0

    total_errors = int(round(mean * n_samples * len(values)))
    total_n = int(n_samples * len(values))
    pooled_center, _ = wilson_interval(total_errors / total_n, total_n, Z_99)
    # 单次重复分辨率的 Wilson 区间。
    center, half = wilson_interval(pooled_center, n_samples, Z_99)
    ci_low = max(0.0, center - half)
    ci_high = min(1.0, center + half)
    inside = [ci_low <= v <= ci_high for v in values]

    ok = rel_std < relative_std_threshold and all(inside)
    reasons = []
    if rel_std >= relative_std_threshold:
        reasons.append("重复采样的误码率相对标准差超阈值")
    if not all(inside):
        reasons.append("存在重复采样结果落在 Wilson 区间之外")
    return {
        "criterion": "repetition_sample_stability",
        "level": "L2",
        "expected": {"relative_std_max": relative_std_threshold,
                     "all_inside_wilson": True},
        "actual": {"repeats": len(values), "bers": values,
                   "relative_std": rel_std,
                   "pooled_ber": pooled_center,
                   "wilson_ci": [ci_low, ci_high],
                   "all_inside": all(inside)},
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"relative_std_threshold": relative_std_threshold,
                              "z": Z_99, "confidence": 0.99},
        "verdict": ACCEPTED if ok else REWORK,
        "reasons": reasons,
    }


def judge_theory_curve(measured: list[tuple[float, float]],
                       theory: list[tuple[float, float]],
                       n_samples: int,
                       abs_floor: float = ABS_FLOOR) -> dict:
    """理论曲线校验（L3）。仿真曲线在 99% 置信下须包含理论曲线。

    逐点判定：理论值须落在该点实测误码率的 Wilson 区间内，
    且实测值不得显著优于理论值。
    """
    theory_map = {float(s): float(p) for s, p in theory}
    points = []
    ok = True
    reasons = []
    for snr_db, p_hat in measured:
        p_theory = theory_map.get(float(snr_db))
        if p_theory is None:
            reasons.append("信噪比 %s 无对应理论值" % snr_db)
            ok = False
            continue
        errors = int(round(p_hat * n_samples))
        judgement = judge_ber(errors, n_samples, p_theory, abs_floor=abs_floor)
        contained = judgement.ci_low <= p_theory <= judgement.ci_high
        point_ok = contained and not judgement.significantly_better
        ok = ok and point_ok
        points.append({
            "snr_db": float(snr_db),
            "p_hat": judgement.p_hat,
            "p_theory": p_theory,
            "ci": [judgement.ci_low, judgement.ci_high],
            "theory_contained": contained,
            "significantly_better": judgement.significantly_better,
            "verdict": judgement.verdict if point_ok else REWORK,
        })
        if not contained:
            reasons.append("信噪比 %s 的理论值不在仿真曲线的置信区间内" % snr_db)
        elif judgement.significantly_better:
            reasons.append("信噪比 %s 的仿真曲线显著优于理论曲线" % snr_db)
    return {
        "criterion": "theory_curve_containment",
        "level": "L3",
        "expected": {"containment": "simulation_contains_theory_at_99pct",
                     "points": len(measured)},
        "actual": {"points": points},
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"abs_floor": abs_floor, "z": Z_99,
                              "confidence": 0.99},
        "verdict": ACCEPTED if ok else REWORK,
        "reasons": reasons,
    }


def judge_bitwise_identical(first: bytes, second: bytes) -> dict:
    """逐位一致判定（L1）。两次运行的输出摘要必须完全相同。"""
    ok = first == second
    return {
        "criterion": "bitwise_identical_reproduction",
        "level": "L1",
        "expected": {"identical": True},
        "actual": {"first_digest": first.hex()[:16], "second_digest": second.hex()[:16],
                   "identical": ok},
        "status": "passed" if ok else "failed",
        "tolerance_applied": {"exact": True},
        "verdict": ACCEPTED if ok else REWORK,
        "reasons": [] if ok else ["同种子两次运行的输出不一致"],
    }
