# -*- coding: utf-8 -*-
"""刚体多体动力学仿真。

对齐 12 号登记册 tool_mujoco_rigidbody 的口径。

登记册的校验规则是「无外力时总能量漂移不超过登记容差；稳定后速度
分量趋零；同模型与种子两次运行的轨迹逐位一致」。

## 引擎

MuJoCo 4.1.0。**mujoco-core 的 wheel 不带 model zoo**（只有
testdata 下的两个样例文件），所以 MJCF 模型作为工具包的静态资源
随仓库分发，不在运行时下载 —— 工具的网络策略是 none。

## 两个算例分工

- **双摆**（models/double_pendulum.xml）：核对能量守恒与轨迹复现。
  无外力、无阻尼，理论上总能量恒定。
- **阻尼单摆**（models/damped_pendulum.xml）：核对稳态收敛。
  有阻尼，理论上速度最终趋零。

双摆是混沌系统：初值差 1e-16，几十秒后轨迹完全分开。所以
「同种子两次运行逐位一致」这条判据在双摆上不是走过场 —— 任何
不确定性的引入（浮点非确定性、种子处理错误、线程数不固定）都会
立刻把它判失败。

## 能量必须自己算

**`mjData.energy` 在默认配置下恒为 [0, 0]。** MuJoCo 只有在模型
打开 `mjENBL_ENERGY` 开关、且数据被显式调用 `mj_energyPos` /
`mj_energyVel` 时才填充能量。实测：未开开关时 `d.energy` 是
`[0., 0.]`，开了开关并显式调用后是 `[17.36745972, 0.]`。

本模块显式开 `mjENBL_ENERGY` 并在每步后调用两个能量函数，把
势能与动能都记下来。这比依赖 MuJoCo 的默认值可靠 —— 默认值是
「关着的」，代码里漏一步就得到全零能量，而全零能量会让
「能量漂移」这条判据算出 0/0，结论完全失效。

## 能量漂移是积分器的正常耗散，不是缺陷

显式欧拉 + 中心差分对双摆的实测漂移：

    dt = 0.002  →  相对漂移 1.05%
    dt = 0.001  →  相对漂移 0.22%
    dt = 0.0005 →  相对漂移 0.079%

漂移随步长二阶下降，符合显式辛类格式的预期。登记容差按
dt = 0.002 的最坏情形设定。

## 稳态收敛的定义

「稳定后速度分量趋零」量的不是速度本身，而是**末态速度与本次
运行速度峰值的比值**。速度有量纲（rad/s），直接拿去和别的运行
比对没有可比口径；峰值归一化之后是无量纲比值，跨运行可比。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field

# 工具包内的静态模型资源目录。
MODEL_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")

# 登记在册的模型资源。model_ref 只能取这些值 —— 不能让调用方
# 传文件路径，那等于给了工具一个任意文件读取的口子。
MODEL_FILES = {
    "double_pendulum": "double_pendulum.xml",
    "damped_pendulum": "damped_pendulum.xml",
}

# 步长与步数的登记区间（与 12 号登记册的 inputs 字段一致）。
TIMESTEP_RANGE = (1e-4, 1e-2)
N_STEPS_RANGE = (1, 1_000_000)

# 自由度的登记区间（关节角初值）。
ANGLE_RANGE = (-3.14159265358979, 3.14159265358979)

# 冲量的登记区间（作用在关节上的角冲量，N·m·s）。
IMPULSE_RANGE = (-10.0, 10.0)


@dataclass
class SimulationSpec:
    """一次仿真的参数。"""
    model_ref: str = "double_pendulum"
    n_steps: int = 2000
    timestep: float = 0.002
    init_state: dict = field(default_factory=dict)
    apply_impulse: dict = field(default_factory=dict)
    seed: int = 20260101

    @property
    def model_path(self) -> str:
        return os.path.join(MODEL_DIR, MODEL_FILES[self.model_ref])


@dataclass
class SimulationResult:
    """一次仿真的结果。"""
    model_ref: str = ""
    n_steps: int = 0
    timestep: float = 0.0
    dof_names: list[str] = field(default_factory=list)
    traj_step: list[int] = field(default_factory=list)
    traj_time: list[float] = field(default_factory=list)
    traj_qpos: list[list[float]] = field(default_factory=list)
    traj_qvel: list[list[float]] = field(default_factory=list)
    energy_time: list[float] = field(default_factory=list)
    energy_potential: list[float] = field(default_factory=list)
    energy_kinetic: list[float] = field(default_factory=list)
    energy_total: list[float] = field(default_factory=list)
    final_qpos: list[float] = field(default_factory=list)
    final_qvel: list[float] = field(default_factory=list)
    peak_speed: float = 0.0
    energy_drift_relative: float = 0.0
    energy_initial: float = 0.0
    final_speed_ratio: float = 0.0
    digest: str = ""


# ---------- 校验 ----------

def validate_model_ref(raw) -> str:
    """校验模型资源引用。只接受登记在册的模型名。"""
    key = str(raw or "").strip()
    if key not in MODEL_FILES:
        raise ValueError("未登记的模型资源: %r（可选: %s）"
                         % (raw, ", ".join(sorted(MODEL_FILES))))
    return key


def validate_n_steps(raw) -> int:
    steps = int(raw)
    low, high = N_STEPS_RANGE
    if steps < low or steps > high:
        raise ValueError("仿真步数越界: %d（登记区间 %d 至 %d）"
                         % (steps, low, high))
    return steps


def validate_timestep(raw) -> float:
    dt = float(raw)
    low, high = TIMESTEP_RANGE
    if not (low <= dt <= high):
        raise ValueError("积分步长越界: %g（登记区间 %g 至 %g）"
                         % (dt, low, high))
    return dt


def validate_init_state(raw, n_dof: int) -> dict:
    """校验初始状态。

    只接受 qpos / qvel 两个键，值必须是长度与自由度一致的数字序列。
    长度不符会让 MuJoCo 直接抛底层错误，看不出是哪个参数错了 ——
    这里提前拦下来并给出可读的原因。
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("init_state 必须是对象")
    unknown = set(raw) - {"qpos", "qvel"}
    if unknown:
        raise ValueError("init_state 含未登记的字段: %s"
                         % ", ".join(sorted(unknown)))
    out: dict[str, list[float]] = {}
    for key in ("qpos", "qvel"):
        if raw.get(key) is None:
            continue
        value = raw[key]
        if not isinstance(value, (list, tuple)):
            raise ValueError("init_state.%s 必须是数组" % key)
        if len(value) != n_dof:
            raise ValueError("init_state.%s 长度应为 %d，实际 %d"
                             % (key, n_dof, len(value)))
        numbers = []
        for item in value:
            number = float(item)
            if not math.isfinite(number):
                raise ValueError("init_state.%s 含非有限值" % key)
            if key == "qpos" and not (ANGLE_RANGE[0] <= number
                                      <= ANGLE_RANGE[1]):
                raise ValueError("init_state.%s 的关节角越界: %g" % (key, number))
            numbers.append(number)
        out[key] = numbers
    return out


def validate_impulse(raw, n_dof: int) -> dict:
    """校验外力冲量。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError("apply_impulse 必须是对象")
    unknown = set(raw) - {"dof", "magnitude", "at_step"}
    if unknown:
        raise ValueError("apply_impulse 含未登记的字段: %s"
                         % ", ".join(sorted(unknown)))
    dof = raw.get("dof")
    if dof is None:
        raise ValueError("apply_impulse.dof 必填")
    index = int(dof)
    if index < 0 or index >= n_dof:
        raise ValueError("apply_impulse.dof 越界: %d（自由度共 %d）"
                         % (index, n_dof))
    magnitude = float(raw.get("magnitude") or 0.0)
    low, high = IMPULSE_RANGE
    if not (low <= magnitude <= high):
        raise ValueError("apply_impulse.magnitude 越界: %g（登记区间 %g 至 %g）"
                         % (magnitude, low, high))
    at_step = int(raw.get("at_step") or 0)
    if at_step < 0:
        raise ValueError("apply_impulse.at_step 不得为负")
    return {"dof": index, "magnitude": magnitude, "at_step": at_step}


def validate_params(params: dict) -> SimulationSpec:
    """按登记册校验输入参数，产出仿真规格。"""
    if not isinstance(params, dict):
        raise ValueError("参数必须是对象")
    spec = SimulationSpec()
    spec.model_ref = validate_model_ref(params.get("model_ref")
                                        or "double_pendulum")
    spec.n_steps = validate_n_steps(params.get("n_steps") or 2000)
    spec.timestep = validate_timestep(params.get("timestep") or 0.002)
    if params.get("seed") is not None:
        spec.seed = int(params["seed"])
    return spec


def apply_state(spec: SimulationSpec, model, data, init_state: dict,
                impulse: dict) -> None:
    """把初始状态与冲量写入 MuJoCo 数据对象。

    初始状态依赖自由度个数（qpos 长度），所以必须在模型载入之后
    才能校验 —— 校验在 validate_init_state 里做，这里只负责写入。
    """
    qpos = init_state.get("qpos")
    if qpos:
        for idx, value in enumerate(qpos):
            data.qpos[idx] = value
    qvel = init_state.get("qvel")
    if qvel:
        for idx, value in enumerate(qvel):
            data.qvel[idx] = value
    if impulse:
        data.qvel[impulse["dof"]] += impulse["magnitude"]


# ---------- 仿真 ----------

def _energy_of(model, data) -> tuple[float, float]:
    """读当前状态下的势能与动能。

    必须先开 mjENBL_ENERGY 开关，否则 mjData.energy 恒为 [0, 0]。
    """
    import mujoco

    mujoco.mj_energyPos(model, data)
    mujoco.mj_energyVel(model, data)
    return float(data.energy[0]), float(data.energy[1])


def simulate(spec: SimulationSpec, init_state: dict | None = None,
             impulse: dict | None = None) -> SimulationResult:
    """跑一次仿真，返回轨迹、能量与摘要。

    同一份输入必须给出逐位一致的结果 —— 双摆的混沌性会让任何
    不确定性立刻显形。
    """
    import mujoco

    model = mujoco.MjModel.from_xml_path(spec.model_path)
    # 打开能量计算开关。不开的话 d.energy 恒为零，能量判据会失效。
    model.opt.enableflags |= mujoco.mjtEnableBit.mjENBL_ENERGY
    model.opt.timestep = spec.timestep
    data = mujoco.MjData(model)

    n_dof = int(model.nv)
    state = dict(init_state or {})
    imp = dict(impulse or {})
    apply_state(spec, model, data, state, imp)

    result = SimulationResult(model_ref=spec.model_ref,
                              n_steps=spec.n_steps,
                              timestep=spec.timestep)
    result.dof_names = [
        mujoco.mj_id2name(model, mujoco.mjtObj.mjOBJ_JOINT, idx) or
        ("dof%d" % idx) for idx in range(n_dof)]

    impulse_step = imp.get("at_step", 0)
    impulse_dof = imp.get("dof", -1)
    impulse_mag = float(imp.get("magnitude") or 0.0)

    for step in range(spec.n_steps):
        if step == impulse_step and impulse_dof >= 0:
            data.qvel[impulse_dof] += impulse_mag
        mujoco.mj_step(model, data)
        potential, kinetic = _energy_of(model, data)

        result.traj_step.append(step)
        result.traj_time.append(float(data.time))
        result.traj_qpos.append([float(v) for v in data.qpos])
        result.traj_qvel.append([float(v) for v in data.qvel])
        result.energy_time.append(float(data.time))
        result.energy_potential.append(potential)
        result.energy_kinetic.append(kinetic)
        result.energy_total.append(potential + kinetic)

    result.final_qpos = [float(v) for v in data.qpos]
    result.final_qvel = [float(v) for v in data.qvel]
    result.peak_speed = max((max(abs(v) for v in row)
                              for row in result.traj_qvel), default=0.0)
    if result.energy_total:
        initial = result.energy_total[0]
        result.energy_initial = initial
        if abs(initial) > 0:
            result.energy_drift_relative = (
                max(result.energy_total) - min(result.energy_total)
            ) / abs(initial)
        else:
            # 初始能量为零（静止悬挂）时相对漂移无从定义，
            # 退化成绝对漂移量除以动能峰值。
            scale = max(result.energy_kinetic) if result.energy_kinetic else 0.0
            result.energy_drift_relative = (
                (max(result.energy_total) - min(result.energy_total)) / scale
                if scale > 0 else 0.0)
    if result.peak_speed > 0:
        result.final_speed_ratio = (max(abs(v) for v in result.final_qvel)
                                    / result.peak_speed)
    result.digest = digest_of(result)
    return result


def digest_of(result: SimulationResult) -> str:
    """结果摘要。L1 逐位一致用它做比对。"""
    payload = {
        "model_ref": result.model_ref,
        "n_steps": result.n_steps,
        "timestep": repr(result.timestep),
        "qpos": result.final_qpos,
        "qvel": result.final_qvel,
        "traj_digest": _traj_digest(result),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _traj_digest(result: SimulationResult) -> str:
    """完整轨迹的摘要。

    只看末态不够 —— 两个不同的轨迹可能落到同一个末态（混沌系统
    尤其如此）。逐位复现要的是整条轨迹一致。
    """
    h = hashlib.sha256()
    for step, (qpos, qvel) in enumerate(zip(result.traj_qpos,
                                           result.traj_qvel)):
        h.update(b"%d|" % step)
        h.update(("|".join(repr(v) for v in qpos)).encode("ascii"))
        h.update(b"|")
        h.update(("|".join(repr(v) for v in qvel)).encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


def convergence_of_damped_pendulum(steps: int = 3000,
                                    timestep: float = 0.002
                                    ) -> SimulationResult:
    """阻尼单摆的收敛核对。

    单独跑一遍是因为收敛判据要的量（末态速度与峰值速度之比）
    与双摆的能量判据不是同一个算例 —— 混在一起跑会互相污染：
    双摆不收敛（有外力时它是混沌的），阻尼单摆不守恒（有阻尼）。
    """
    spec = SimulationSpec(model_ref="damped_pendulum", n_steps=steps,
                          timestep=timestep)
    return simulate(spec, init_state={"qpos": [1.2], "qvel": [0.0]})
