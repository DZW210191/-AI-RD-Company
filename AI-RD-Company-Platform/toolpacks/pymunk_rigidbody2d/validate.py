# -*- coding: utf-8 -*-
"""二维刚体碰撞与接触动力学的校验判据。

照 12 号登记册 tool_pymunk_rigidbody2d 的三条规则落地：

1. 由反弹高度反推的等效恢复系数落在登记区间内；
2. 碰撞后总能量不超过碰撞前；
3. 同参数与种子两次运行逐位一致。

## 第 1 条量的是等效恢复系数本身，容差由登记区间折算

恢复系数是无量纲量，登记册给的是**区间**（[0.6, 1.0]），不是单点
期望值。折算口径：期望值取区间中点，容差取区间半宽 ——

    expected = (lower + upper) / 2
    tolerance = (upper - lower) / 2

于是「落在登记区间内」恰好等价于 |实测 − 中点| ≤ 半宽。相对容差取
0（区间宽度是登记定的，不能再叠加相对容差）。

阶段 7 的独立复核链路拿两轮运行的同一测量点（p_hat）做比对 —— 判据
的实质是「接触恢复系数有没有达到登记要求」，而不是「它恰好等于
多少」。

## 第 2 条量的也是比值

能量有量纲（J），换一组质量与恢复系数就换了单位，没有可比口径。
量的是**碰撞后动能 / 碰撞前动能**，无量纲，期望值 1（能量不增）。

## 第 3 条是布尔结论

逐位一致要么成立要么不成立，走 compare_binary_results。
"""
from __future__ import annotations

from toolpacks._common import judge_binary, judge_ratio

from toolpacks.pymunk_rigidbody2d import simulate


def judge_restitution_within_registered_range(
        measured: float, lower: float = simulate.RESTITUTION_LOWER,
        upper: float = simulate.RESTITUTION_UPPER,
        sample_count: int = 0) -> dict:
    """由反弹高度反推的等效恢复系数落在登记区间内。

    期望值取登记区间中点，容差取区间半宽。
    """
    if upper <= lower:
        return judge_binary("restitution_within_registered_range", "L2",
                            False, "登记区间非法",
                            detail={"lower": lower, "upper": upper})
    measured = float(measured)
    expected = (lower + upper) / 2.0
    tolerance = (upper - lower) / 2.0
    return judge_ratio(
        "restitution_within_registered_range", "L2", measured, expected,
        relative=0.0, abs_floor=tolerance,
        reason_text=("等效恢复系数 %.6f 超出登记区间 [%.3f, %.3f]"
                     % (measured, lower, upper)),
        extra_actual={"registered_lower": lower,
                      "registered_upper": upper,
                      "sample_count": sample_count})


def judge_no_energy_gain_on_bounce(energy_ratio: float,
                                    tolerance: float = 1e-9) -> dict:
    """碰撞后总能量不超过碰撞前。

    量的是碰撞后动能与碰撞前动能之比，期望值 1（不增）。容差按
    绝对下限给：离散求解器的误差只会让能量略减，不会增加，所以上界
    只需要留一点数值余量。
    """
    measured = float(energy_ratio)
    ok = measured <= 1.0 + tolerance
    return judge_ratio(
        "no_energy_gain_on_bounce", "L2", measured, 1.0,
        relative=0.0, abs_floor=tolerance, mode="upper",
        reason_text=("碰撞后动能与碰撞前之比 %.6f 超过 1，碰撞凭空"
                     "产生了能量" % measured),
        extra_actual={"threshold": 1.0 + tolerance})


def judge_reproducible_run(first_digest: str, second_digest: str) -> dict:
    """同参数与种子两次运行逐位一致。"""
    ok = first_digest == second_digest
    return judge_binary(
        "reproducible_run", "L1", ok,
        "同参数与种子下两次运行结果不一致",
        detail={"first_digest": first_digest[:16],
                "second_digest": second_digest[:16]})
