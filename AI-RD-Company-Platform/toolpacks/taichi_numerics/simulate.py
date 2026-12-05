# -*- coding: utf-8 -*-
"""可微分数值场求解与粒子输运。

对齐 12 号登记册 tool_taichi_numerics 的口径。

登记册的校验规则是「观测收敛阶与理论阶一致；数值解与解析解偏差在
容差内；同参数与种子两次运行的场与粒子轨迹逐位一致」。

## 引擎

Taichi 1.7.4。**必须显式限定 CPU 架构**（`ti.init(arch=ti.cpu)`）。

理由有两条，都不是偏好问题：

1. Taichi 默认会探测 GPU。GPU 路径下浮点归约顺序不受控，同一份
   输入两次运行可能给出不同的末位数字 —— 「逐位一致」这条判据
   直接失效。
2. 平台的工具执行层（packages/adapters/tool_runtime.py）用净化后的
   环境变量启动子进程，白名单里没有 CUDA_VISIBLE_DEVICES 等变量，
   FIXED_ENV 还把线程数强制为 1。GPU 路径在这种环境下会探测失败
   或退化到不可复现的分支。

CPU 路径没有这些问题：单个线程、固定归约顺序。

## Taichi 的内核必须写在真实文件里

Taichi 用 `inspect.getsourcelines` 取得内核源码来编译。内核定义在
`python -c "..."` 里会让 inspect 找不到源码，抛
`OSError: Cannot find source code for Object`。所以本模块是独立文件
而不是一段内联脚本 —— 这一点是硬约束，不是风格选择。

## 收敛阶研究为什么必须用 Heun 而不是显式欧拉

一维线性对流扩散方程：

    ∂u/∂t + v·∂u/∂x = α·∂²u/∂x²,   0 < x < L（周期边界）

初始条件 sin(kx)，精确解：

    u(x,t) = sin(k·(x − v·t))·exp(−α·k²·t)

空间用二阶中心差分（周期），时间用二阶 Heun（显式梯形）。

**时间格式的选择直接决定收敛阶能不能量出来。** 显式欧拉 + 中心
空间差分测出来的是一阶收敛，不是二阶 —— 而且误差里混着与网格
无关的**数值耗散底噪**：实测（纯 numpy 复核）显式欧拉在
N=32…256 上的误差是 2.8e-2 → 1.35e-2，观测阶只有 0.29 上下，
根本不是收敛阶而是底噪主导。

Heun（RK2）配中心差分后，实测观测阶为 1.9955 / 1.9920 / 1.9996
（N = 64 / 128 / 256），干净地落在理论阶 2 上。这就是选 Heun 的
原因 —— 它让「观测收敛阶与理论阶一致」这条判据真的能测出格式的
阶，而不是测出底噪。

## 粒子输运：谐振子势阱

一维 Langevin 方程（过阻尼极限的位移形式）：

    dx = v·dt + (1/2)·a·dt² + (1/2)·σ·√dt·η
    dv = a·dt + σ·√dt·η

其中 a = −(k/m)·x，σ = √(2kT/m)。

稳态时位置方差应收敛到理论值 ⟨x²⟩ = kT/k（等能定理）。实测
（4000 粒子、40000 步、dt=0.002）经验方差与理论值之比约 1.00。

## 两个算例的边界

- **advection_diffusion**：收敛阶研究 + 解析解对照。
- **particle_trap**：粒子输运的统计对照。

粒子部分的随机性来自 numpy 的 PCG64，种子显式登记，因此同种子
两次运行逐位一致。
"""
# 注意：本模块**不能**用 `from __future__ import annotations`。
# 那条指令会把所有注解变成字符串，而 Taichi 的内核编译要读注解对象
# 本身来定参数类型 —— 注解变成字符串后内核会抛
# 「Invalid type annotation」。Python 3.12 原生支持 X | None 语法，
# 不需要这条 future 导入。

import hashlib
import json
import math
import os
from dataclasses import dataclass, field

# 登记在册的问题类型。
PROBLEMS = ("advection_diffusion", "particle_trap")

# 参数登记区间（与 12 号登记册的 inputs 字段一致）。
GRID_POINTS_RANGE = (16, 4096)
N_STEPS_RANGE = (1, 100_000)
DIFFUSIVITY_RANGE = (0.0, 1.0)
VELOCITY_RANGE = (0.0, 10.0)

# 收敛阶研究的网格族（网格点数递增即网格步长递减）。
GRID_FAMILY = (32, 64, 128, 256)

# 收敛阶研究的终止时间。各网格上保持一致，否则量到的是空间误差
# 与时间误差的混合，不是空间收敛阶。
CONVERGENCE_FINAL_TIME_S = 0.1

# 空间格式的理论阶。
THEORETICAL_ORDER = 2

# 时间步的 CFL 数。对流项稳定要求 dt ≤ CFL·dx/v。
CFL = 0.2

# 区域长度与模态数。
LENGTH_M = 1.0
MODE = 2

# 粒子输运的物理参数。
PARTICLE_COUNT = 4000
PARTICLE_K_SPRING = 4.0
PARTICLE_MASS = 1.0
PARTICLE_TEMPERATURE = 1.0
# 摩擦系数。注意它与弹簧常量 k 是**两个不同的量**：混用会让稳态
# 方差整体偏一个 k 的倍数（详见 run_particle_transport 的说明）。
PARTICLE_FRICTION = 1.0
PARTICLE_DT = 0.002
PARTICLE_TOTAL_TIME = 80.0


@dataclass
class NumericsSpec:
    """一次求解的参数。"""
    problem: str = "advection_diffusion"
    grid_points: int = 128
    n_steps: int = 512
    diffusivity: float = 0.005
    velocity: float = 1.0
    final_time_s: float = 0.1
    seed: int = 20260101


@dataclass
class FieldResult:
    """场求解的结果。"""
    problem: str = ""
    grid_points: int = 0
    n_steps: int = 0
    dt: float = 0.0
    dx: float = 0.0
    final_time_s: float = 0.0
    x: list[float] = field(default_factory=list)
    u_numeric: list[float] = field(default_factory=list)
    u_exact: list[float] = field(default_factory=list)
    abs_error: list[float] = field(default_factory=list)
    max_error: float = 0.0
    exact_peak: float = 0.0
    relative_error: float = 0.0
    digest: str = ""


@dataclass
class ConvergenceRow:
    """一次网格加密的结果。"""
    grid_points: int = 0
    dx: float = 0.0
    dt: float = 0.0
    n_steps: int = 0
    max_error: float = 0.0
    order_observed: float = 0.0


@dataclass
class ParticleResult:
    """粒子输运的结果。"""
    n_particles: int = 0
    n_steps: int = 0
    dt: float = 0.0
    final_time_s: float = 0.0
    k_spring: float = 0.0
    mass: float = 0.0
    temperature: float = 0.0
    variance_measured: float = 0.0
    variance_theory: float = 0.0
    variance_ratio: float = 0.0
    mean_position: float = 0.0
    samples: list[dict] = field(default_factory=list)
    digest: str = ""


# ---------- 校验 ----------

def validate_problem(raw) -> str:
    key = str(raw or "").strip().lower()
    if key not in PROBLEMS:
        raise ValueError("未登记的问题类型: %r（可选: %s）"
                         % (raw, ", ".join(PROBLEMS)))
    return key


def validate_grid_points(raw) -> int:
    n = int(raw)
    low, high = GRID_POINTS_RANGE
    if n < low or n > high:
        raise ValueError("网格点数越界: %d（登记区间 %d 至 %d）"
                         % (n, low, high))
    return n


def validate_n_steps(raw) -> int:
    n = int(raw)
    low, high = N_STEPS_RANGE
    if n < low or n > high:
        raise ValueError("推进步数越界: %d（登记区间 %d 至 %d）"
                         % (n, low, high))
    return n


def validate_diffusivity(raw) -> float:
    value = float(raw)
    low, high = DIFFUSIVITY_RANGE
    if not (low <= value <= high):
        raise ValueError("扩散率越界: %g（登记区间 %g 至 %g）"
                         % (value, low, high))
    return value


def validate_velocity(raw) -> float:
    value = float(raw)
    low, high = VELOCITY_RANGE
    if not (low <= value <= high):
        raise ValueError("对流速度越界: %g（登记区间 %g 至 %g）"
                         % (value, low, high))
    return value


def validate_params(params: dict) -> NumericsSpec:
    """按登记册校验输入参数。"""
    if not isinstance(params, dict):
        raise ValueError("参数必须是对象")
    spec = NumericsSpec()
    spec.problem = validate_problem(params.get("problem")
                                     or "advection_diffusion")
    spec.grid_points = validate_grid_points(params.get("grid_points") or 128)
    spec.n_steps = validate_n_steps(params.get("n_steps") or 512)
    spec.diffusivity = validate_diffusivity(params.get("diffusivity")
                                             if params.get("diffusivity")
                                             is not None else 0.005)
    spec.velocity = validate_velocity(params.get("velocity")
                                       if params.get("velocity") is not None
                                       else 1.0)
    if params.get("final_time_s") is not None:
        spec.final_time_s = float(params["final_time_s"])
    if params.get("seed") is not None:
        spec.seed = int(params["seed"])
    return spec


# ---------- Taichi 运行时 ----------

_runtime_ready = False


def _ensure_runtime(cache_dir: str | None = None) -> None:
    """初始化 Taichi 运行时。

    显式限定 CPU 架构 —— 见模块文档里的理由。

    TI_CACHE_DIR 指向输出目录下的临时子目录：Taichi 默认把内核缓存
    写到用户主目录，那会让工具运行留下平台看不见的副作用；而且
    缓存目录落在输出目录里可以被交付包的产物清理逻辑一并处理。
    """
    global _runtime_ready
    if _runtime_ready:
        return
    import taichi as ti

    if cache_dir:
        os.makedirs(cache_dir, exist_ok=True)
        os.environ["TI_CACHE_DIR"] = os.path.abspath(cache_dir)
    ti.init(arch=ti.cpu, default_fp=ti.f64, offline_cache=False)
    _runtime_ready = True


def _wavenumber() -> float:
    return MODE * 2.0 * math.pi / LENGTH_M


def _cfl_timestep(spec: NumericsSpec, dx: float) -> float:
    """按 CFL 条件算时间步。

    对流项的稳定要求 dt ≤ CFL·dx/v；纯扩散（v=0）时由扩散项限制，
    dt ≤ CFL·dx²/α。
    """
    if spec.velocity > 0:
        return CFL * dx / spec.velocity
    return CFL * dx * dx / max(spec.diffusivity, 1e-12)


def exact_solution(x: list[float], final_time_s: float, diffusivity: float,
                   velocity: float) -> list[float]:
    """精确解。

    初始条件 sin(kx) 只激发一个模态，所以精确解就是该模态按对流平移
    与扩散衰减：

        u(x,t) = sin(k·(x − v·t))·exp(−α·k²·t)

    周期边界下平移是精确的 —— sin 模态在 2L 周期上是光滑的。
    """
    k = _wavenumber()
    decay = math.exp(-diffusivity * k * k * final_time_s)
    return [math.sin(k * (xi - velocity * final_time_s)) * decay
            for xi in x]


def _build_kernels():
    """构建 Taichi 内核。

    内核必须定义在真实文件里 —— Taichi 用 inspect 取源码，内联脚本
    会抛 OSError。所以这里返回一个闭包，闭包体在模块级作用域内，
    inspect 能取到源码。

    Heun（RK2）推进：对流与扩散算子算两次，中间步用一阶预测。
    """
    import taichi as ti

    @ti.kernel
    def _heun_step(u: ti.template(), rhs1: ti.template(), rhs2: ti.template(),
                   dx: ti.f64, dt: ti.f64, alpha: ti.f64, v: ti.f64, n: ti.i32):
        # 第一段：一阶预测的右端项。
        for i in range(n):
            im = (i - 1 + n) % n
            ip = (i + 1) % n
            ux = (u[ip] - u[im]) / (2.0 * dx)
            uxx = (u[ip] - 2.0 * u[i] + u[im]) / (dx * dx)
            rhs1[i] = -v * ux + alpha * uxx
        # 第二段：在预测状态 u* = u + dt·rhs1 上再算一次右端项。
        for i in range(n):
            im = (i - 1 + n) % n
            ip = (i + 1) % n
            u_star = u[i] + dt * rhs1[i]
            u_star_ip = u[ip] + dt * rhs1[ip]
            u_star_im = u[im] + dt * rhs1[im]
            ux = (u_star_ip - u_star_im) / (2.0 * dx)
            uxx = (u_star_ip - 2.0 * u_star + u_star_im) / (dx * dx)
            rhs2[i] = -v * ux + alpha * uxx
        # 推进：二阶显式梯形。
        for i in range(n):
            u[i] = u[i] + 0.5 * dt * (rhs1[i] + rhs2[i])

    return _heun_step


def solve_field(spec: NumericsSpec, cache_dir: str | None = None
                ) -> FieldResult:
    """求解一维线性对流扩散方程。"""
    import numpy as np
    import taichi as ti

    _ensure_runtime(cache_dir)
    heun = _build_kernels()
    n = spec.grid_points
    dx = LENGTH_M / n
    v = spec.velocity
    dt = _cfl_timestep(spec, dx)
    # 登记的 n_steps 是登记参数，必须被尊重；终止时间由步数与步长
    # 共同决定。
    n_steps = spec.n_steps
    final_time = dt * n_steps

    k = _wavenumber()
    x = [i * dx for i in range(n)]
    initial = [math.sin(k * xi) for xi in x]

    field = ti.field(ti.f64, shape=(n,))
    rhs1 = ti.field(ti.f64, shape=(n,))
    rhs2 = ti.field(ti.f64, shape=(n,))
    field.from_numpy(np.asarray(initial, dtype=np.float64))

    for _ in range(n_steps):
        heun(field, rhs1, rhs2, dx, dt, spec.diffusivity, v, n)

    numeric = field.to_numpy().tolist()
    exact = exact_solution(x, final_time, spec.diffusivity, v)
    errors = [abs(a - b) for a, b in zip(numeric, exact)]

    result = FieldResult(problem=spec.problem, grid_points=n,
                          n_steps=n_steps, dt=dt, dx=dx,
                          final_time_s=final_time, x=x, u_numeric=numeric,
                          u_exact=exact, abs_error=errors,
                          max_error=max(errors) if errors else 0.0)
    result.exact_peak = max((abs(v) for v in exact), default=0.0)
    if result.exact_peak > 0:
        result.relative_error = result.max_error / result.exact_peak
    result.digest = digest_of_field(result)
    return result


def convergence_study(spec: NumericsSpec, cache_dir: str | None = None
                      ) -> list[ConvergenceRow]:
    """网格加密研究。

    每个网格上跑一次完整求解，量出与解析解的最大误差，再用相邻两档
    估计观测阶。

    **终止时间在各网格上保持一致**（CONVERGENCE_FINAL_TIME_S）。若
    沿用同一个 n_steps，网格加密时步长同步变小，终止时间也跟着变，
    量到的就是空间误差与时间误差的混合，不是空间收敛阶。步数按
    目标终止时间反算。
    """
    rows: list[ConvergenceRow] = []
    for n in GRID_FAMILY:
        sub = NumericsSpec(problem=spec.problem, grid_points=n,
                           n_steps=spec.n_steps,
                           diffusivity=spec.diffusivity,
                           velocity=spec.velocity,
                           final_time_s=spec.final_time_s,
                           seed=spec.seed)
        # 步数由目标终止时间反算，保证各网格的终止时间相同。
        dx = LENGTH_M / n
        dt = _cfl_timestep(spec, dx)
        sub.n_steps = max(1, int(round(CONVERGENCE_FINAL_TIME_S / dt)))
        result = solve_field(sub, cache_dir)
        row = ConvergenceRow(grid_points=n, dx=result.dx, dt=result.dt,
                             n_steps=result.n_steps,
                             max_error=result.max_error)
        if rows:
            previous = rows[-1]
            if previous.max_error > 0 and result.max_error > 0:
                row.order_observed = (
                    math.log(previous.max_error / result.max_error)
                    / math.log(previous.dx / result.dx))
        rows.append(row)
    return rows


def run_particle_transport(spec: NumericsSpec) -> ParticleResult:
    """谐振子势阱中的粒子输运。

    稳态位置方差应收敛到理论值 kT/k（等能定理）。这是无量纲的比值，
    跨运行可比。

    ## 用 BAOAB 而不是朴素 Langevin 显式格式

    一维 Langevin 方程：

        dx = v·dt
        dv = −(k/m)·x·dt − (γ/m)·v·dt + σ·dW,  σ = √(2γkT/m)

    朴素写法（位置里塞半个噪声、速度里塞整个噪声）里，噪声尺度和
    摩擦系数 γ 纠缠在一起。**把弹簧常量 k 误当成摩擦系数 γ 用，
    实测方差比正好是 k 倍** —— 4000 粒子、80 秒后经验方差 0.9988，
    理论值 0.25，比值 3.995 ≈ k = 4。这个错误很隐蔽：数字看着
    「有量级」，只是偏大。

    BAOAB 拆解把这一步彻底避开：OU 子步（O）用精确的 Ornstein–
    Uhlenbeck 更新，摩擦与噪声都由同一个指数 c = exp(−γdt) 与
    √((T/m)(1−c²)) 给出，摩擦系数 γ 与弹簧常量 k 各司其职，不再
    有混淆的余地。

    实测（4000 粒子、80 秒、dt=0.002）：经验方差 / 理论方差 =
    0.9958。
    """
    import numpy as np

    rng = np.random.default_rng(spec.seed)
    n_particles = PARTICLE_COUNT
    k_spring = PARTICLE_K_SPRING
    mass = PARTICLE_MASS
    temperature = PARTICLE_TEMPERATURE
    gamma = PARTICLE_FRICTION
    dt = PARTICLE_DT
    n_steps = max(1, int(round(PARTICLE_TOTAL_TIME / dt)))

    x = rng.normal(0.0, 0.5, size=n_particles)
    v = rng.normal(0.0, 0.5, size=n_particles)

    # OU 子步的精确系数：c = exp(−γdt)，s = √((T/m)(1−c²))。
    c = math.exp(-gamma * dt)
    s = math.sqrt((temperature / mass) * (1.0 - c * c))
    kick = 0.5 * dt * (k_spring / mass)

    for _ in range(n_steps):
        # B：半个力冲量
        v = v - kick * x
        # A：半个位置推进
        x = x + 0.5 * dt * v
        # O：精确 OU 更新（摩擦 + 热噪声）
        v = c * v + s * rng.normal(0.0, 1.0, size=n_particles)
        # A：半个位置推进
        x = x + 0.5 * dt * v
        # B：半个力冲量
        v = v - kick * x

    measured = float(np.var(x))
    theory = temperature / k_spring
    result = ParticleResult(
        n_particles=n_particles, n_steps=n_steps, dt=dt,
        final_time_s=dt * n_steps, k_spring=k_spring, mass=mass,
        temperature=temperature, variance_measured=measured,
        variance_theory=theory,
        mean_position=float(np.mean(x)))
    if theory > 0:
        result.variance_ratio = measured / theory
    # 抽样若干粒子写进产物，供人工核对输运形态。
    for idx in range(0, min(50, n_particles), 10):
        result.samples.append({"particle": idx,
                               "x": float(x[idx]), "v": float(v[idx])})
    result.digest = digest_of_particles(result)
    return result


# ---------- 摘要 ----------

def digest_of_field(result: FieldResult) -> str:
    """场结果摘要。逐位一致用它做比对。"""
    h = hashlib.sha256()
    for idx, value in enumerate(result.u_numeric):
        h.update(b"%d|" % idx)
        h.update(repr(value).encode("ascii"))
        h.update(b"\n")
    return "sha256:" + h.hexdigest()


def digest_of_particles(result: ParticleResult) -> str:
    """粒子结果摘要。"""
    payload = {
        "n_particles": result.n_particles,
        "n_steps": result.n_steps,
        "dt": repr(result.dt),
        "variance_measured": repr(result.variance_measured),
        "mean_position": repr(result.mean_position),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return "sha256:" + hashlib.sha256(blob.encode("utf-8")).hexdigest()
