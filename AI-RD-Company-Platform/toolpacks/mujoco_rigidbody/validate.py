# -*- coding: utf-8 -*-
"""刚体多体动力学的校验判据。

照 12 号登记册 tool_mujoco_rigidbody 的三条规则落地：

1. 无外力时总能量漂移不超过登记容差；
2. 稳定后速度分量趋零；
3. 同模型与种子两次运行的轨迹逐位一致。

## 为什么第 1 条量的不是「能量漂移本身」而是比值

能量漂移是有量纲的（J），换一套模型（不同杆长、不同质量）就换了
单位，没有可比口径。登记册要的是「漂移不超过登记容差」，那容差
也得跟着模型变。所以量的是**相对漂移**：漂移量除以初始总能量。

相对漂移是无量纲比值，期望值 0，容差按绝对下限给。

## 第 2 条量的也是比值

速度有量纲（rad/s），直接和别的运行比没有意义。量的是**末态速度
与本次运行速度峰值之比** —— 峰值归一化之后无量纲，跨运行可比，
判据的实质是「收敛了没有」而不是「速度恰好是多少」。

## 第 3 条是布尔结论

逐位一致要么成立要么不成立，走 compare_binary_results。
"""
from __future__ import annotations

from toolpacks._common import judge_binary, judge_ratio

# 能量相对漂移的登记上限。实测（显式欧拉，dt=0.002，双摆）：
# 相对漂移约 1.05%；dt=0.001 降到 0.22%。步长越小越好，但登记册
# 允许的步长区间下界是 1e-4，这里取一个既能容纳 dt=0.002 的正常
# 耗散、又能让「积分器明显发散」失败的阈值。
ENERGY_DRIFT_THRESHOLD = 0.05

# 稳态速度比（末态速度 / 峰值速度）的登记上限。实测阻尼单摆
# 3000 步后为 7.2e-12，即完全收敛。取 1e-6 意味着「速度已降到
# 峰值的百万分之一以下」才算收敛。
FINAL_SPEED_RATIO_THRESHOLD = 1e-6


def judge_energy_conservation_within_tolerance(drift_relative: float,
                                                initial_energy: float,
                                                has_external_force: bool
                                                ) -> dict:
    """无外力时总能量漂移不超过登记容差。

    有外力（施加了冲量）时能量本就该变，这条判据不适用 —— 判为
    不适用而不是通过，否则有外力的算例会拿到一个「能量守恒已
    确认」的假结论。
    """
    if has_external_force:
        return judge_binary("energy_conservation_within_tolerance", "L2",
                            False,
                            "本次运行施加了外部冲量，能量守恒判据不适用",
                            detail={"external_force": True})
    if abs(initial_energy) <= 0:
        return judge_binary("energy_conservation_within_tolerance", "L2",
                            False, "初始总能量为零，无法归一化漂移",
                            detail={"initial_energy": initial_energy})
    measured = float(drift_relative)
    ok = measured <= ENERGY_DRIFT_THRESHOLD
    return judge_ratio(
        "energy_conservation_within_tolerance", "L2", measured, 0.0,
        relative=0.0, abs_floor=ENERGY_DRIFT_THRESHOLD, mode="upper",
        reason_text=("总能量相对漂移 %.6g 超过登记容差 %.6g"
                     % (measured, ENERGY_DRIFT_THRESHOLD)),
        extra_actual={"initial_energy": initial_energy,
                      "threshold": ENERGY_DRIFT_THRESHOLD,
                      "external_force": False})


def judge_final_state_converges(final_speed_ratio: float,
                                 peak_speed: float) -> dict:
    """稳定后速度分量趋零。

    量的是末态速度与本次运行速度峰值之比 —— 无量纲且跨运行可比。
    """
    if peak_speed <= 0:
        return judge_binary("final_state_converges", "L2", False,
                            "本次运行速度峰值为零，无法归一化末态速度",
                            detail={"peak_speed": peak_speed})
    measured = float(final_speed_ratio)
    ok = measured <= FINAL_SPEED_RATIO_THRESHOLD
    return judge_ratio(
        "final_state_converges", "L2", measured, 0.0,
        relative=0.0, abs_floor=FINAL_SPEED_RATIO_THRESHOLD, mode="upper",
        reason_text=("末态速度与峰值速度之比 %.6g 超过登记阈值 %.6g，"
                     "未收敛" % (measured, FINAL_SPEED_RATIO_THRESHOLD)),
        extra_actual={"peak_speed": peak_speed,
                      "threshold": FINAL_SPEED_RATIO_THRESHOLD})


def judge_trajectory_reproducible(first_digest: str,
                                  second_digest: str) -> dict:
    """同模型与种子两次运行的轨迹逐位一致。"""
    ok = first_digest == second_digest
    return judge_binary(
        "trajectory_reproducible", "L1", ok,
        "同模型与种子下两次运行结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
