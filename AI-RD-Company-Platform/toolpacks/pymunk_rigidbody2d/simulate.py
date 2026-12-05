# -*- coding: utf-8 -*-
"""二维刚体碰撞与接触动力学仿真。

对齐 12 号登记册 tool_pymunk_rigidbody2d 的口径。

登记册的校验规则是「由反弹高度反推的等效恢复系数落在登记区间内；
碰撞后总能量不超过碰撞前；同参数与种子两次运行逐位一致」。

## 引擎

Pymunk 7.4.0（Chipmunk 的 Python 绑定）。

**Pymunk 7.x 的 API 与旧版不同**，两处踩坑必须记住：

1. **shape 通过构造函数的第一个参数挂到 body 上**：
   `pymunk.Circle(body, radius)`、`pymunk.Segment(body, a, b, radius)`。
   旧版的 `body.add_shape(shape)` 在 7.x 里**不存在** ——
   AttributeError: 'Body' object has no attribute 'add_shape'。

2. **shape 必须显式 `space.add(shape)`**。把 shape 挂到 body 上
   只是设了归属关系，不会把它加进空间。漏了这一步的后果很隐蔽：
   球照样自由落体（重力是空间的属性），但**永远碰不到地面** ——
   因为地面压根不在空间里。实测表现为球无限下坠，反弹事件数为 0。

   另一个后果是形状的静息质量会算到 body 上，导致 body 的质量与
   设定值不符。

## Chipmunk 的恢复系数是**两个形状弹性系数之积**

这是最容易算错的一处。碰撞的实际恢复系数是

    e_effective = e_shape1 × e_shape2

实测：地面 0.85 + 球 0.85 → 实际速度比 0.7225（= 0.85²），不是 0.85。
若两边都设成登记的 0.85，量出来的等效恢复系数就恒定偏小 15%，
判据会误判成「接触没生效」。

所以本模块把**地面的弹性系数固定为 1.0**，让球侧独自承担全部弹性：
e_effective = 1.0 × e_ball = e_ball。实测球侧 0.85 时速度比精确到
0.8500，高度比 0.8351。

## 静止抖动必须按撞击速度过滤

球最终停下来后，Chipmunk 的接触求解器仍在每一步做位置修正，法向
速度会在零附近来回翻。判据「法向速度由负转正」会把这些抖动全部
算成触地事件 —— 实测 2400 步里判出 **649 次**「碰撞」，其中绝大多数
的 vy_in ≈ 0，速度比毫无意义。

加一道**撞击速度门限**（MIN_IMPACT_SPEED_M）后，同样的运行只判出
27 次真实反弹，速度比全部精确到 0.8500。

## 恢复系数的测量：两种口径

- **速度比**：碰撞前后的法向速度之比。这是接触解算器实际执行的
  恢复系数，最直接。
- **高度比**：由反弹高度反推的等效恢复系数 e = √(h₂/h₁)。

登记册写的是「由反弹高度反推的等效恢复系数落在登记区间内」，
所以主判据量的是**高度比**。速度比作为对照一并记录。

两者的差异来自离散时间步与接触面偏移：Pymunk 的接触求解器在有限
步长下不会精确达到设定的弹性系数，实测（弹性系数 0.85、步长
1/240 s）：速度比 0.8500，高度比 0.8351。

登记区间取 [0.6, 1.0] —— 上界 1.0 来自能量不增（不能凭空造能量），
下界 0.6 留出离散求解的余量，同时能抓住「恢复系数被写错」或
「接触没生效」这类缺陷。

## 能量判据量的是比值

碰撞后的总动能与碰撞前之比是无量纲的。比率 ≤ 1 表示碰撞没有
凭空产生动能 —— 数值求解器的离散误差只会让能量略微减少，不会
增加，所以容差按绝对下限给。

## 反弹高度按飞行段统计

小球在两次触地之间完成一次「上升—下降」，这一段的最高点就是
反弹后达到的高度。但事件发生的那一刻（触地）根本不知道这一段的
最高点 —— 它还在未来的时间里。所以段最高点必须在该段结束时
（下一次触地时）才知道，高度比因此比事件数少一个样本。

高度一律**自接触面起算**：球心静止时并不在 y=0（地面是半径
GROUND_THICKNESS 的粗线段，球心停在 BALL_RADIUS + GROUND_THICKNESS
处），若拿球心高度直接开方算比值，最后几次小反弹会被这个固定偏移
严重扭曲。

## 确定性

Pymunk 的求解是确定性的：没有随机数，同样的初值必然给出同样的
轨迹。所以「同参数与种子两次运行逐位一致」这条判据是对实现的
自检 —— 若中间引入了任何不确定性（时间步依赖、字典遍历顺序、
浮点非确定性），它会立刻失败。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field

# 参数登记区间（与 12 号登记册的 inputs 字段一致）。
DROP_HEIGHT_RANGE = (0.001, 100.0)
MASS_RANGE = (0.001, 1000.0)
RESTITUTION_RANGE = (0.0, 1.0)
GRAVITY_RANGE = (0.1, 100.0)
N_STEPS_RANGE = (10, 1_000_000)

# 积分步长（秒）。Pymunk 的接触求解精度与步长直接相关：步长越大，
# 离散误差越大，反弹高度比与速度比的偏离也越大。
TIMESTEP_S = 1.0 / 240.0

# 小球半径与地面半厚。
BALL_RADIUS = 0.05
GROUND_THICKNESS = 0.1
GROUND_HALF_WIDTH = 100.0

# 落地判定：球心低于这个高度即视为触地。
CONTACT_HEIGHT = 0.05

# 撞击速度门限（m/s）。低于此值的「由负转正」判为接触求解器的静止
# 抖动，不算一次落地事件。
MIN_IMPACT_SPEED_M = 0.05

# 参与高度比统计的最小段高（m）。低于此值的飞行段是数值残渣，
# 算出来的比值没有物理意义。
MIN_APEX_M = 1e-3

# 等效恢复系数的登记区间。
RESTITUTION_LOWER = 0.6
RESTITUTION_UPPER = 1.0


@dataclass
class DropSpec:
    """一次落球仿真的参数。"""
    drop_height_m: float = 3.0
    ball_mass_kg: float = 1.0
    restitution: float = 0.85
    gravity: float = 9.81
    n_steps: int = 2400
    seed: int = 20260101


@dataclass
class BounceEvent:
    """一次落地事件。"""
    index: int = 0
    time_s: float = 0.0
    x_m: float = 0.0
    vy_in: float = 0.0
    vy_out: float = 0.0
    velocity_ratio: float = 0.0
    height_before_m: float = 0.0
    height_after_m: float = 0.0
    height_ratio: float = 0.0


@dataclass
class DropResult:
    """一次落球仿真的结果。"""
    n_steps: int = 0
    timestep: float = 0.0
    drop_height_m: float = 0.0
    ball_mass_kg: float = 0.0
    restitution: float = 0.0
    gravity: float = 0.0
    bounce_count: int = 0
    events: list[BounceEvent] = field(default_factory=list)
    height_ratios: list[float] = field(default_factory=list)
    velocity_ratios: list[float] = field(default_factory=list)
    restitution_equivalent: float = 0.0
    restitution_velocity_equivalent: float = 0.0
    energy_ratio_before_after: float = 0.0
    max_energy_ratio: float = 0.0
    final_position: list[float] = field(default_factory=list)
    trajectory: list[dict] = field(default_factory=list)
    digest: str = ""


# ---------- 校验 ----------

def validate_drop_height(raw) -> float:
    value = float(raw)
    low, high = DROP_HEIGHT_RANGE
    if not (low <= value <= high):
        raise ValueError("下落高度越界: %g（登记区间 %g 至 %g）"
                         % (value, low, high))
    return value


def validate_mass(raw) -> float:
    value = float(raw)
    low, high = MASS_RANGE
    if not (low <= value <= high):
        raise ValueError("小球质量越界: %g（登记区间 %g 至 %g）"
                         % (value, low, high))
    return value


def validate_restitution(raw) -> float:
    value = float(raw)
    low, high = RESTITUTION_RANGE
    if not (low <= value <= high):
        raise ValueError("恢复系数越界: %g（登记区间 %g 至 %g）"
                         % (value, low, high))
    return value


def validate_gravity(raw) -> float:
    value = float(raw)
    low, high = GRAVITY_RANGE
    if not (low <= value <= high):
        raise ValueError("重力加速度越界: %g（登记区间 %g 至 %g）"
                         % (value, low, high))
    return value


def validate_n_steps(raw) -> int:
    value = int(raw)
    low, high = N_STEPS_RANGE
    if value < low or value > high:
        raise ValueError("仿真步数越界: %d（登记区间 %d 至 %d）"
                         % (value, low, high))
    return value


def validate_params(params: dict) -> DropSpec:
    """按登记册校验输入参数。"""
    if not isinstance(params, dict):
        raise ValueError("参数必须是对象")
    spec = DropSpec()
    spec.drop_height_m = validate_drop_height(
        params.get("drop_height_m") if params.get("drop_height_m") is not None
        else 3.0)
    spec.ball_mass_kg = validate_mass(
        params.get("ball_mass_kg") if params.get("ball_mass_kg") is not None
        else 1.0)
    spec.restitution = validate_restitution(
        params.get("restitution") if params.get("restitution") is not None
        else 0.85)
    spec.gravity = validate_gravity(
        params.get("gravity") if params.get("gravity") is not None else 9.81)
    spec.n_steps = validate_n_steps(params.get("n_steps") or 2400)
    if params.get("seed") is not None:
        spec.seed = int(params["seed"])
    return spec


# ---------- 仿真 ----------

def _build_space(spec: DropSpec):
    """建空间、地面与小球。

    Pymunk 7.x 的两处关键点见模块文档：shape 构造时带 body，且必须
    显式 space.add(shape)。

    地面弹性系数固定为 1.0 —— Chipmunk 的实际恢复系数是两形状弹性
    之积，弹性全部由球侧承担，登记的 restitution 才是真正的接触
    恢复系数。
    """
    import pymunk

    space = pymunk.Space()
    space.gravity = (0.0, -spec.gravity)

    ground = pymunk.Body(body_type=pymunk.Body.STATIC)
    ground_shape = pymunk.Segment(
        ground, (-GROUND_HALF_WIDTH, 0.0), (GROUND_HALF_WIDTH, 0.0),
        GROUND_THICKNESS)
    ground_shape.elasticity = 1.0
    ground_shape.friction = 0.0
    space.add(ground)
    space.add(ground_shape)

    ball = pymunk.Body(spec.ball_mass_kg,
                       pymunk.moment_for_circle(spec.ball_mass_kg, 0.0,
                                                BALL_RADIUS))
    ball.position = (0.0, spec.drop_height_m)
    ball_shape = pymunk.Circle(ball, BALL_RADIUS)
    ball_shape.elasticity = spec.restitution
    ball_shape.friction = 0.0
    space.add(ball)
    space.add(ball_shape)

    return space, ball, ball_shape


def simulate(spec: DropSpec) -> DropResult:
    """跑一次落球仿真。

    ## 落地事件以「法向速度由负转正」为判据

    比「位置低于某高度」精确：位置判据会把小球在地面附近的小幅抖动
    算成多次触地。

    ## 撞击速度门限过滤静止抖动

    球停下来之后接触求解器仍在每步做位置修正，法向速度在零附近来回
    翻，判据会把它们全算成触地（实测 2400 步判出 649 次）。加一道
    MIN_IMPACT_SPEED_M 门限后只剩真实反弹。

    ## 反弹高度按**飞行段**统计，不在事件时刻回填

    小球在两次触地之间完成一次「上升—下降」，这一段的最高点就是
    反弹后达到的高度。但事件发生的那一刻（触地）根本不知道这一段
    的最高点 —— 它还在未来的时间里。所以段最高点必须在**该段结束
    时**（下一次触地时）才知道。

    统计口径是维护飞行段的最高点序列：

        apexes[0] = 第 0 段最高点（下落段）
        apexes[1] = 第 1 段最高点（第 1 次反弹后的上升顶点）

    第 j 次触地发生在第 j 段的末尾，所以：

        第 j 次事件的高度比 = sqrt(apexes[j+1] / apexes[j])

    上界出现在哪：第 j 次事件的高度比要等到第 j+1 次触地才可算，
    所以**最后一次事件的高度比通常未知**。高度比样本数因此是事件数
    减一。
    """
    import pymunk

    space, ball, _shape = _build_space(spec)

    result = DropResult(n_steps=spec.n_steps, timestep=TIMESTEP_S,
                         drop_height_m=spec.drop_height_m,
                         ball_mass_kg=spec.ball_mass_kg,
                         restitution=spec.restitution, gravity=spec.gravity)

    # 球心静止时的位置，即接触面所在的高度。
    contact_level = BALL_RADIUS + GROUND_THICKNESS
    prev_vy = ball.velocity.y
    # 当前飞行段的最高点（自接触面起算）。
    segment_max = float(ball.position.y) - contact_level
    # 已完成的飞行段的最高点序列。
    apexes: list[float] = []

    for step in range(spec.n_steps):
        prev_vy = ball.velocity.y
        space.step(TIMESTEP_S)
        vy = ball.velocity.y
        y = float(ball.position.y)

        height = y - contact_level
        if height > segment_max:
            segment_max = height

        result.trajectory.append({
            "step": step,
            "time_s": step * TIMESTEP_S,
            "x_m": float(ball.position.x),
            "y_m": y,
            "vx_ms": float(ball.velocity.x),
            "vy_ms": vy,
        })

        if prev_vy < 0.0 <= vy and abs(prev_vy) >= MIN_IMPACT_SPEED_M:
            # 法向速度由负转正且撞击速度足够 —— 一次真实碰撞，
            # 本段飞行结束。
            apexes.append(segment_max)
            segment_max = height
            velocity_ratio = abs(vy / prev_vy) if prev_vy != 0 else 0.0
            event = BounceEvent(
                index=len(result.events), time_s=step * TIMESTEP_S,
                x_m=float(ball.position.x), vy_in=float(prev_vy),
                vy_out=float(vy), velocity_ratio=velocity_ratio)
            result.events.append(event)
            result.velocity_ratios.append(velocity_ratio)

    # 用段最高点回填每个事件的高度与高度比。
    for event in result.events:
        j = event.index
        if j < len(apexes):
            event.height_before_m = float(apexes[j])
        if j + 1 < len(apexes):
            after = float(apexes[j + 1])
            # 接触求解的离散误差可能让球心短暂低于接触面，此时高度
            # 为负、比例无意义 —— 该样本作废而不是算出负数开方。
            if (event.height_before_m > MIN_APEX_M and after > MIN_APEX_M):
                event.height_after_m = after
                event.height_ratio = math.sqrt(after / event.height_before_m)

    result.height_ratios = [e.height_ratio for e in result.events
                            if e.height_ratio > 0]
    result.bounce_count = len(result.events)
    if result.height_ratios:
        result.restitution_equivalent = sum(result.height_ratios) / len(
            result.height_ratios)
    if result.velocity_ratios:
        result.restitution_velocity_equivalent = sum(
            result.velocity_ratios) / len(result.velocity_ratios)
    result.final_position = [float(ball.position.x), float(ball.position.y)]

    # 能量：碰撞前的动能与碰撞后的动能之比。
    # 碰撞前速度由 vy_in 给出，碰撞后由 vy_out 给出；动能比 = (vy_out/vy_in)²。
    ratios = []
    for event in result.events:
        if event.vy_in != 0:
            ratios.append((event.vy_out / event.vy_in) ** 2)
    if ratios:
        result.energy_ratio_before_after = max(ratios)
        result.max_energy_ratio = max(ratios)

    result.digest = digest_of(result)
    return result


def digest_of(result: DropResult) -> str:
    """结果摘要。逐位一致用它做比对。

    摘要覆盖**整条轨迹**而不只是末态：接触求解在末态上可能给出相同
    的舍入结果，但中间轨迹已经不同了。
    """
    h = hashlib.sha256()
    for row in result.trajectory:
        h.update(("%d|%.12f|%.12f|%.12f|%.12f\n" % (
            row["step"], row["x_m"], row["y_m"],
            row["vx_ms"], row["vy_ms"])).encode("ascii"))
    payload = {
        "n_steps": result.n_steps,
        "timestep": repr(result.timestep),
        "drop_height_m": repr(result.drop_height_m),
        "mass": repr(result.ball_mass_kg),
        "restitution": repr(result.restitution),
        "gravity": repr(result.gravity),
        "bounce_count": result.bounce_count,
        "events": [[round(e.time_s, 12), round(e.x_m, 12),
                    repr(e.vy_in), repr(e.vy_out)]
                   for e in result.events],
        "final_position": result.final_position,
        "trajectory_sha256": h.hexdigest(),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()
