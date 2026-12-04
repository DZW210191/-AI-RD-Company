# -*- coding: utf-8 -*-
"""网格与时间步无关性数值求解。

对齐 12 号登记册 tool_fem_solver 的口径。

登记册的校验规则是「观测收敛阶与理论阶一致；加密后关键量变化低于
登记阈值；解析解对照在容差内；高阶算法须确认数值稳定性区间」。

## 求解的问题

登记册说「具体物理问题尚未选定」。这里选定**一维热传导问题**作为
登记的标准算例，因为它同时具备：

- 精确解析解（能核对收敛阶与误差常数）；
- 明确的陡峭区（能给出加密判据）；
- 二阶、四阶格式的收敛阶可以从网格上直接量出来。

问题：

    ∂u/∂t = α · ∂²u/∂x²,   0 < x < L
    u(x, 0) = sin(k·x),   k = m·π/L
    u(0, t) = u(L, t) = 0

## 三个容易出错的点（实现里必须分清）

### 一、有限域解析解 vs 无限域热核

精确解有三种等价写法：

    u(x,t) = sin(k·x)·exp(−α·k²·t)                       （单一模态）
    u(x,t) = (1/√(4παt))·exp(−x²/(4αt))                   （无限域热核）
    u(x,t) = sin(πx/L)·exp(−α(π/L)²t)                     （m = 1）

第一种在 t=0 处成立且是问题的谱分解里唯一被激发的模态（初始条件是
正弦），所以它就是精确解。第二种给出的是**无限域**的热核，两者在
t→0 时一致，在有限 t 时因边界反射而不同 —— 两者不能混用，这是实现
里最容易出的错。

### 二、模态数 m 必须是偶数

高阶空间格式的边界处理是本工具的简化：把区间视为 [0, L) 的周期域，
靠初始条件本身满足齐次边界条件。

- m = 2 时，sin(2πx/L) 延拓到 2L 周期是**光滑**的（一阶、二阶导数在
  缝合处都连续），四阶差分对它可以取到 4 阶收敛。
- m = 1 时，sin(πx/L) 的周期延拓在 x = L 处**斜率跳变**（左导数
  −k、右导数 +k）。周期延拓不光滑，四阶模板在该点的截断误差是 O(h²)
  而不是 O(h⁴)，整场收敛阶被这个点钉死在 2 阶 —— 而且这个错误只在
  四阶格式上暴露，二阶格式看不出来，很容易蒙混过关。

所以默认 m = 2，并在校验里拒绝奇数模态。

### 三、θ 法的系数不能重复计入 1/dx²

θ 法：

    (I − θ·Δt·α·L_h) u^{n+1} = (I + (1−θ)·Δt·α·L_h) u^n

其中 L_h 是**已经含 1/dx² 的离散拉普拉斯算子**。若再乘一个
r = αΔt/dx²，就等于把扩散系数放大了 dx² 倍 —— 网格一加密解就发散，
看上去像收敛阶测量失败，根因却在系数上。

## 数值格式

### 空间

一维均匀网格 N 个节点（周期域，首尾相接）。两种空间离散：

- **二阶中心差分**：(u_{i+1} − 2u_i + u_{i−1})/dx²
- **四阶中心差分**：五点模板 (−u_{i+2} + 16u_{i+1} − 30u_i + 16u_{i−1}
  − u_{i−2}) / (12 dx²)

两个格式都是**循环矩阵**（circulant），所以：

- 线性方程组可以用稠密 LU 直接解（`method="direct"`，本工具默认）；
- 也可以用离散傅里叶对角化精确求解（`method="fft"`）。

两条路径在数学上等价但浮点实现不同，本工具把它们互为交叉校验 ——
一条路径出错时另一条会立刻暴露。

### 时间

θ 法：θ = 1 是隐式欧拉（一阶时间），θ = 1/2 是 Crank-Nicolson（二阶
时间）。

θ 法是线性时不变的常系数映射，u^N = G^N·u^0，所以 N 步可以一步算完
（gain^N）。这条路径（fft）与逐步稠密 LU（direct）数学等价、浮点实现
不同，互为交叉校验。

### 观测收敛阶

**空间与时间的误差必须分开量**，否则观测到的阶既不是空间阶也不是时
间阶。

设半离散方程（离散空间算子 + 连续时间）的精确解为

    u_semi = e^{α·L_h·T}·u₀

它是循环矩阵上可精确算出的（离散 Fourier 对角化）。它是两项研究各自
的**正确参照**：

- **空间收敛研究**：被测量的场用**时间精确推进**（就是 u_semi），参
  照是连续问题的解析解。量出来的是纯空间误差。

  若改用 θ 法推进再与解析解比，量到的是空间误差与时间误差的混合。
  Δt 固定时，时间误差（隐式欧拉 O(Δt)）不随网格加密而减小，于是收敛
  阶被时间误差按死 —— 四阶格式会量出接近 1 的「空间阶」，那其实与空
  间格式无关。

- **时间步扫描**：被测量的场是 θ 法的推进结果，参照是 u_semi。量出来
  的是纯时间误差。

  拿连续解析解当参照会混入空间误差；拿「极小时间步的数值解」当参照
  会引入参照自身的误差，与被测误差同量级，比值失真。

空间：

    p = log(|e_h| / |e_{h/2}|) / log(h / (h/2))

时间：

    p = log(|e_Δt| / |e_Δt/2|) / log(Δt / (Δt/2))

### Richardson 外推

用两个相邻网格把主误差项 h^p 消掉：

    v_extrap = (h_c^p·v_f − h_f^p·v_c) / (h_c^p − h_f^p)

p = 2 时是 (4v_f − v_c)/3，p = 4 时是 (16v_f − v_c)/15。

外推后的误差应当比最细网格的误差还小一个量级（对应收敛阶加一），
这是外推是否真的生效的判据。

## 陡峭区与加密判据

误差密度集中在曲率最大处。对 sin(kx)，|u''| = k²|sin(kx)| 的最大值
在 x = L/(2m)。特征长度取 1/k（曲率变化的尺度），
`grid_points_per_scale = (1/k)/dx` 就是该处的网格分辨率。低于登记
阈值就需要加密。

注意本算例的陡峭区是**几何上固定**的（初始条件决定），不是时间演化
出来的边界层；把它叫「边界层」会误导。半无限扩散问题真正的前缘在
x = 2√(αt)、层厚 ~ √(αt)，那是另一个问题族，本工具不覆盖。

## 数值稳定性区间

纯扩散没有对流项，不存在 CFL 限制：

- θ = 1（隐式欧拉）：放大因子 g = 1/(1+|K|) ∈ (0,1]，无条件稳定；
- θ = 1/2（Crank-Nicolson）：g = (1−|K|/2)/(1+|K|/2) ∈ [0,1)，无条件
  稳定；

其中 K = Δt·α·λ_k ≤ 0 是每个 Fourier 模态的无量纲步长。

工具**确认**这一点而不是假定：把放大因子在整个谱上取模的最大值算
出来核对，并给出显式推进作为对照的极限 r ≤ 2/ρ（ρ 是拉普拉斯算子
的谱半径缩放值：二阶 4，四阶 64/12）。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass

import numpy as np

# 登记的求解器。
SOLVERS = ("theta_implicit", "theta_crank_nicolson")

# 登记的空间离散格式。
SPACE_SCHEMES = ("second_order", "fourth_order")

# 空间格式的理论收敛阶。
THEORICAL_ORDER = {"second_order": 2, "fourth_order": 4}

# 时间格式的理论收敛阶。
TIME_ORDER = {"theta_implicit": 1, "theta_crank_nicolson": 2}

# 网格族最小长度。至少三个递减网格才能估计收敛阶并做 Richardson
# 外推。
MIN_MESH_FAMILY = 3

# 时间步族最小长度。同样至少三个。
MIN_STEP_FAMILY = 3


@dataclass
class ProblemSpec:
    """问题定义。"""
    name: str = "heat_1d_diffusion"
    length_m: float = 1.0
    """区域长度。"""
    diffusivity: float = 0.01
    """热扩散率。"""
    final_time_s: float = 0.5
    """终止时间。"""
    n_time_steps: int = 2000
    """空间收敛研究使用的时间步数。"""
    observation_x: float = 0.25
    """观测点的位置（应落在陡峭区）。"""
    mode: int = 2
    """初始条件的模态数 m，u(x,0) = sin(mπx/L)。必须是偶数。"""


@dataclass
class SolveResult:
    """一次求解的结果。"""
    scheme: str = ""
    solver: str = ""
    n_points: int = 0
    n_time_steps: int = 0
    dx: float = 0.0
    dt: float = 0.0
    u: np.ndarray | None = None
    """最终时刻的场。"""
    x: np.ndarray | None = None
    """网格坐标。"""
    value: float = 0.0
    """观测点的数值解。"""
    exact: float = 0.0
    """观测点的精确解。"""
    error: float = 0.0
    """观测点的绝对误差。"""
    max_field_error: float = 0.0
    """全场的最大绝对误差。"""
    refinement_region_x: float = 0.0
    """陡峭区（曲率最大处）位置。"""
    grid_points_per_scale: float = 0.0
    """陡峭区特征长度上的网格点数。"""
    digest: str = ""
    """结果摘要（L1 逐位一致用）。"""


# ---------- 校验 ----------

def validate_problem(raw) -> ProblemSpec:
    """校验问题定义。"""
    if not isinstance(raw, dict):
        raise ValueError("problem 必须是对象")
    spec = ProblemSpec()
    if raw.get("name"):
        spec.name = str(raw["name"])
    for key in ("length_m", "diffusivity", "final_time_s", "n_time_steps",
                "observation_x", "mode"):
        if raw.get(key) is not None:
            setattr(spec, key, type(getattr(spec, key))(raw[key]))
    if spec.length_m <= 0:
        raise ValueError("区域长度非正")
    if spec.diffusivity <= 0:
        raise ValueError("扩散率非正")
    if spec.final_time_s <= 0:
        raise ValueError("终止时间非正")
    if spec.n_time_steps <= 0:
        raise ValueError("时间步数非正")
    if not (0.0 < spec.observation_x < spec.length_m):
        raise ValueError("观测点必须落在区域内部")
    if spec.mode < 2 or spec.mode % 2 != 0:
        raise ValueError("模态数 m 必须是大于等于 2 的偶数：奇数模态的周期"
                         "延拓在缝合处斜率跳变，会把四阶格式的收敛阶压到 2")
    return spec


def validate_mesh_family(raw) -> list[int]:
    """校验网格族。至少三个严格递增的网格点数。

    登记册写的是「至少三个递减网格」—— 递减的是网格步长 h，所以
    网格点数是递增的。按点数递增排列，h 就自动递减。
    """
    if not isinstance(raw, list) or len(raw) < MIN_MESH_FAMILY:
        raise ValueError("mesh_family 至少需要 %d 个网格" % MIN_MESH_FAMILY)
    points: list[int] = []
    for item in raw:
        n = int(item)
        if n < 8:
            raise ValueError("网格点数过小: %d" % n)
        points.append(n)
    if points != sorted(points):
        raise ValueError("mesh_family 必须按从粗到细排列（网格点数递增）")
    for a, b in zip(points, points[1:]):
        if a >= b:
            raise ValueError("mesh_family 必须严格递增")
    return points


def validate_step_family(raw) -> list[int]:
    """校验时间步族。至少三个严格递增的时间步数。"""
    if not isinstance(raw, list) or len(raw) < MIN_STEP_FAMILY:
        raise ValueError("time_step_family 至少需要 %d 个时间步" %
                         MIN_STEP_FAMILY)
    steps: list[int] = []
    for item in raw:
        n = int(item)
        if n < 1:
            raise ValueError("时间步数非正: %d" % n)
        steps.append(n)
    if steps != sorted(steps):
        raise ValueError("time_step_family 必须按从粗到细排列")
    for a, b in zip(steps, steps[1:]):
        if a == b:
            raise ValueError("time_step_family 必须严格递增")
    return steps


def validate_scheme(name: str) -> str:
    """校验空间格式。"""
    key = str(name or "").lower()
    if key not in SPACE_SCHEMES:
        raise ValueError("未登记的空间格式: " + str(name))
    return key


def validate_solver(name: str) -> str:
    """校验求解器。"""
    key = str(name or "").lower()
    if key not in SOLVERS:
        raise ValueError("未登记的求解器: " + str(name))
    return key


def theta_of(solver: str) -> float:
    """θ 法的 θ 值。θ=1 是隐式欧拉，θ=1/2 是 Crank-Nicolson。"""
    solver = validate_solver(solver)
    return 1.0 if solver == "theta_implicit" else 0.5


# ---------- 精确解 ----------

def wavenumber(spec: ProblemSpec) -> float:
    """空间波数 k = mπ/L。"""
    return spec.mode * math.pi / spec.length_m


def exact_solution(x: np.ndarray, spec: ProblemSpec) -> np.ndarray:
    """精确解。

    初始条件 sin(kx) 只激发一个模态，所以精确解就是该模态按扩散因子
    衰减：

        u(x,t) = sin(k·x) · exp(−α·k²·t)

    这是**有限域**的精确解。无限域的热核写法在 t>0 时不含边界反射，
    与本问题的初边值条件不符 —— 两者不能混用。
    """
    x = np.asarray(x, dtype=np.float64)
    k = wavenumber(spec)
    return np.sin(k * x) * np.exp(-spec.diffusivity * k * k
                                   * spec.final_time_s)


def refinement_region_x(spec: ProblemSpec) -> float:
    """陡峭区（曲率最大处）位置。

    |u''| = k²|sin(kx)| 的最大值在 kx = π/2 处，即 x = L/(2m)。
    """
    return spec.length_m / (2.0 * spec.mode)


def characteristic_length(spec: ProblemSpec) -> float:
    """陡峭区的特征长度 1/k。"""
    return 1.0 / wavenumber(spec)


# ---------- 空间离散 ----------

def laplacian_eigenvalues(n_points: int, dx: float, scheme: str) -> np.ndarray:
    """循环拉普拉斯算子的离散特征值。

    循环矩阵的特征向量是离散 Fourier 模式，所以特征值可以直接写成
    波数的闭式：

    二阶：λ(θ) = −2(1 − cos θ)/dx²
    四阶：λ(θ) = (−2cos 2θ + 32cos θ − 30)/(12 dx²)

    这些是**离散算子**的特征值（含截断误差），不是连续算子的 −k² ——
    收敛阶正是从两者的差别里量出来的。
    """
    scheme = validate_scheme(scheme)
    theta = 2.0 * np.pi * np.arange(n_points, dtype=np.float64) / n_points
    if scheme == "fourth_order":
        lam = (-2.0 * np.cos(2.0 * theta) + 32.0 * np.cos(theta)
               - 30.0) / (12.0 * dx * dx)
    else:
        lam = -2.0 * (1.0 - np.cos(theta)) / (dx * dx)
    return lam


def laplacian_first_row(n_points: int, scheme: str) -> np.ndarray:
    """循环拉普拉斯算子矩阵的第一行。"""
    scheme = validate_scheme(scheme)
    row = np.zeros(n_points, dtype=np.float64)
    if scheme == "fourth_order":
        row[0] = -30.0
        row[1] = 16.0
        row[2] = -1.0
        row[n_points - 2] = -1.0
        row[n_points - 1] = 16.0
        row = row / 12.0
    else:
        row[0] = -2.0
        row[1] = 1.0
        row[n_points - 1] = 1.0
    return row


def build_laplacian_matrix(n_points: int, dx: float,
                            scheme: str) -> np.ndarray:
    """循环拉普拉斯算子矩阵。

    模板 (L_h u)_i = Σ_k c_k · u_{i+k}，所以矩阵元素 A[i, j] =
    c_{(j − i) mod n}。直接按这个式子构造，不依赖 scipy.linalg.circulant
    的参数约定（各版本签名不一致）。
    """
    scheme = validate_scheme(scheme)
    row = laplacian_first_row(n_points, scheme)
    idx = (np.arange(n_points)[None, :]
           - np.arange(n_points)[:, None]) % n_points
    return row[idx] / (dx * dx)


def apply_laplacian(u: np.ndarray, dx: float, scheme: str) -> np.ndarray:
    """对向量施加离散拉普拉斯算子（O(N) 的模板实现）。"""
    scheme = validate_scheme(scheme)
    if scheme == "fourth_order":
        return (-np.roll(u, -2) + 16.0 * np.roll(u, -1) - 30.0 * u
                + 16.0 * np.roll(u, 1) - np.roll(u, 2)) / (12.0 * dx * dx)
    return (np.roll(u, -1) - 2.0 * u + np.roll(u, 1)) / (dx * dx)


# ---------- 求解 ----------

def semi_discrete_solution(spec: ProblemSpec, n_points: int,
                            scheme: str) -> np.ndarray:
    """半离散方程的精确解。

    离散拉普拉斯算子 L_h 作用在初始场上，得到的半离散 ODE

        du/dt = α·L_h·u,   u(0) = u₀

    的精确解是 e^{α·L_h·T}·u₀。循环矩阵的特征向量是离散 Fourier 模式，
    所以这一步可以精确算出来 —— **不含任何时间离散误差**，只含空间
    离散误差。

    它是两项研究各自的**正确参照**：

    - 时间步扫描拿它与 θ 法的推进结果比，量的是**纯时间误差**；
    - 空间收敛研究拿**时间精确推进**的结果与连续解析解比，量的才是
      **纯空间误差**。

    不把两种误差分开的话，量到的阶既不是空间阶也不是时间阶。
    """
    scheme = validate_scheme(scheme)
    dx = spec.length_m / n_points
    x = np.arange(n_points, dtype=np.float64) * dx
    lam = laplacian_eigenvalues(n_points, dx, scheme)
    u0 = np.sin(wavenumber(spec) * x)
    spectrum = np.fft.fft(u0) * np.exp(spec.diffusivity * lam
                                       * spec.final_time_s)
    return np.real(np.fft.ifft(spectrum))


def solve_time_exact(spec: ProblemSpec, n_points: int, scheme: str,
                     method: str = "fft") -> np.ndarray:
    """时间上精确、空间上离散的结果。

    这就是 e^{αL_hT}u₀ —— 用离散空间算子，但时间上不做任何离散。
    空间收敛研究必须用它：若改用 θ 法推进，时间误差（O(Δt) 或
    O(Δt²)）会混进观测到的误差里，把空间收敛阶按死 —— 四阶格式配
    隐式欧拉时，Δt 固定则时间误差不随网格加密而减小，量出来的
    「空间阶」会塌到 1 附近，而那其实与空间格式无关。
    """
    scheme = validate_scheme(scheme)
    if method == "fft":
        return semi_discrete_solution(spec, n_points, scheme)
    if method == "direct":
        import scipy.linalg

        dx = spec.length_m / n_points
        x = np.arange(n_points, dtype=np.float64) * dx
        laplacian = build_laplacian_matrix(n_points, dx, scheme)
        expm = scipy.linalg.expm(spec.diffusivity * spec.final_time_s
                                  * laplacian)
        return expm @ np.sin(wavenumber(spec) * x)
    raise ValueError("未知的线性求解方式: " + str(method))


def solve(spec: ProblemSpec, n_points: int, scheme: str, solver: str,
          n_time_steps: int | None = None,
          method: str = "fft") -> SolveResult:
    """在给定网格上求解。

    时间推进用 θ 法：

        (I − θ·Δt·α·L_h) u^{n+1} = (I + (1−θ)·Δt·α·L_h) u^n

    method="fft"（默认）：利用循环矩阵的离散 Fourier 对角化精确求解。
        θ 法是线性时不变的常系数映射，u^N = G^N u^0，所以 N 步可以一步
        算完 —— gain**N。
    method="direct"：稠密 LU 直接解线性方程组，逐步推进。

    两条路径数学等价、浮点实现不同，互为交叉校验。默认走 fft 是因为
    它快得多（时间步扫描要跑上万步），direct 留作独立复核路径。
    """
    scheme = validate_scheme(scheme)
    solver = validate_solver(solver)
    theta = theta_of(solver)
    steps = int(n_time_steps if n_time_steps else spec.n_time_steps)
    if steps <= 0:
        raise ValueError("时间步数非正")

    dx = spec.length_m / n_points
    dt = spec.final_time_s / steps
    x = np.arange(n_points, dtype=np.float64) * dx
    k = wavenumber(spec)
    u0 = np.sin(k * x)

    if method == "fft":
        lam = laplacian_eigenvalues(n_points, dx, scheme)
        kappa = spec.diffusivity * dt * lam
        gain = (1.0 + (1.0 - theta) * kappa) / (1.0 - theta * kappa)
        spectrum = np.fft.fft(u0) * (gain ** steps)
        u = np.real(np.fft.ifft(spectrum))
    elif method == "direct":
        import scipy.linalg

        laplacian = build_laplacian_matrix(n_points, dx, scheme)
        mat = np.eye(n_points) - theta * dt * spec.diffusivity * laplacian
        lu = scipy.linalg.lu_factor(mat)
        u = u0.copy()
        for _ in range(steps):
            rhs = u + (1.0 - theta) * dt * spec.diffusivity * \
                apply_laplacian(u, dx, scheme)
            u = scipy.linalg.lu_solve(lu, rhs)
    else:
        raise ValueError("未知的线性求解方式: " + str(method))

    exact_field = exact_solution(x, spec)
    index = int(round(spec.observation_x / dx)) % n_points
    value = float(u[index])
    exact = float(exact_field[index])
    scale = characteristic_length(spec)

    digest = hashlib.sha256(
        np.asarray(u, dtype=np.float64).tobytes()).hexdigest()
    return SolveResult(
        scheme=scheme, solver=solver, n_points=n_points, n_time_steps=steps,
        dx=dx, dt=dt, u=u, x=x, value=value, exact=exact,
        error=abs(value - exact),
        max_field_error=float(np.max(np.abs(u - exact_field))),
        refinement_region_x=refinement_region_x(spec),
        grid_points_per_scale=scale / dx,
        digest=digest)


# ---------- 收敛研究 ----------

def observed_order(err_coarse: float, err_fine: float,
                   dx_coarse: float, dx_fine: float) -> float:
    """观测收敛阶。

    p = log(e_coarse / e_fine) / log(dx_coarse / dx_fine)
    """
    if err_fine <= 0 or err_coarse <= 0:
        return 0.0
    if dx_coarse <= 0 or dx_fine <= 0 or dx_coarse == dx_fine:
        return 0.0
    return math.log(err_coarse / err_fine) / math.log(dx_coarse / dx_fine)


def convergence_study(spec: ProblemSpec, mesh_family: list[int],
                      scheme: str, solver: str) -> list[dict]:
    """空间收敛研究：在网格族上逐个求解，给出误差与观测收敛阶。

    误差的参照是**连续问题的解析解**，但被测量的场用的是**时间精确
    推进**（e^{αL_hT}u₀），不是 θ 法推进。区别很要紧：

    - 若用 θ 法推进再与解析解比，量到的是「空间误差 + 时间误差」的
      混合。隐式欧拉的时间误差是 O(Δt)，四阶格式的空间误差是 O(h⁴)；
      Δt 固定时时间误差不随网格加密而减小，于是收敛阶被时间误差钉死，
      量出来的根本不是空间收敛阶。
    - 用时间精确推进，量的才是纯空间误差。

    同时报告 θ 法实际推进的结果与解析解的偏差（`error_vs_exact`），
    那是**交付解的总误差** —— 两个数都在表里，看的人能分清「格式本身
    准不准」和「这次算出来的结果准不准」。
    """
    rows: list[dict] = []
    previous: dict | None = None
    for n in mesh_family:
        reference = solve_time_exact(spec, n, scheme)
        exact_field = exact_solution(
            np.arange(n, dtype=np.float64) * (spec.length_m / n), spec)
        spatial_error = float(np.max(np.abs(reference - exact_field)))

        result = solve(spec, n, scheme, solver)
        field = np.asarray(result.u, dtype=np.float64)
        total_error = float(np.max(np.abs(field - exact_field)))

        row = {
            "n_points": n,
            "dx": result.dx,
            "dt": result.dt,
            "value": result.value,
            "exact": result.exact,
            "error": spatial_error,
            "error_vs_exact": total_error,
            "max_field_error": result.max_field_error,
            "order_observed": 0.0,
            "refinement_region_x": result.refinement_region_x,
            "grid_points_per_scale": result.grid_points_per_scale,
        }
        if previous is not None:
            row["order_observed"] = observed_order(
                previous["error"], row["error"], previous["dx"], row["dx"])
        rows.append(row)
        previous = row
    return rows


def richardson_extrapolation(values: list[float], dxs: list[float],
                             order: int) -> float:
    """Richardson 外推后的解。

        v_extrap = (h_c^p·v_f − h_f^p·v_c) / (h_c^p − h_f^p)

    用两个相邻网格把主误差项 h^p 消掉。p = 2 时是 (4v_f − v_c)/3，
    p = 4 时是 (16v_f − v_c)/15。
    """
    if len(values) < 2 or len(dxs) < 2:
        return 0.0
    v_coarse, v_fine = values[-2], values[-1]
    h_coarse, h_fine = dxs[-2], dxs[-1]
    if h_coarse <= h_fine:
        return v_fine
    pc = h_coarse ** order
    pf = h_fine ** order
    denominator = pc - pf
    if abs(denominator) < 1e-300:
        return v_fine
    return (pc * v_fine - pf * v_coarse) / denominator


def time_step_scan(spec: ProblemSpec, n_points: int, scheme: str,
                   solver: str, step_family: list[int]) -> list[dict]:
    """时间步无关性扫描。

    参照是**半离散方程的精确解** e^{αL_hT}u₀：它在同一网格上，但不含
    任何时间离散误差。因此「本步长解与半离散解之差」就是纯时间离散
    误差 —— 拿连续解析解当参照的话，量出来的是空间误差与时间误差的
    混合，看不出时间收敛阶；拿「极小时间步的数值解」当参照则会引入
    参照自身的误差，与被测量的误差同量级，比值失真。
    """
    reference = semi_discrete_solution(spec, n_points, scheme)

    rows: list[dict] = []
    previous: dict | None = None
    for steps in step_family:
        result = solve(spec, n_points, scheme, solver, n_time_steps=steps)
        time_error = float(np.max(np.abs(
            np.asarray(result.u, dtype=np.float64) - reference)))
        row = {
            "n_points": n_points,
            "n_time_steps": steps,
            "dt": result.dt,
            "value": result.value,
            "reference": "semi_discrete_exact",
            "time_error": time_error,
            "order_observed": 0.0,
        }
        if previous is not None:
            row["order_observed"] = observed_order(
                previous["time_error"], time_error, previous["dt"],
                result.dt)
        rows.append(row)
        previous = row
    return rows


# ---------- 稳定性 ----------

def spectral_radius_scaled(scheme: str) -> float:
    """拉普拉斯算子的谱半径缩放值 ρ（λ_max = ρ/dx²）。

    二阶：max |−2(1−cos θ)| = 4。
    四阶：max |(−2cos2θ + 32cos θ − 30)/12| 在 θ = π 处取到 64/12。
    """
    scheme = validate_scheme(scheme)
    if scheme == "fourth_order":
        return 64.0 / 12.0
    return 4.0


def stability_interval(scheme: str, solver: str, spec: ProblemSpec,
                       n_points: int) -> dict:
    """稳定区间与放大因子的数值确认。

    纯扩散没有对流项：θ = 1 与 θ = 1/2 的时间推进都**无条件稳定**，
    没有 CFL 限制；四阶空间格式对周期光滑问题也是无条件稳定的。

    但工具必须**确认**这一点而不是假定：把放大因子在整个谱上取模的
    最大值算出来核对，并给出显式推进作为对照的极限 r ≤ 2/ρ。
    """
    scheme = validate_scheme(scheme)
    solver = validate_solver(solver)
    theta = theta_of(solver)
    rho = spectral_radius_scaled(scheme)

    dx = spec.length_m / n_points
    dt = spec.final_time_s / spec.n_time_steps
    lam = laplacian_eigenvalues(n_points, dx, scheme)
    kappa = spec.diffusivity * dt * lam
    gain = (1.0 + (1.0 - theta) * kappa) / (1.0 - theta * kappa)
    max_gain = float(np.max(np.abs(gain)))

    return {
        "scheme": scheme,
        "solver": solver,
        "theta": theta,
        "spectral_radius_scaled": rho,
        "lambda_max_per_dx2": rho,
        "max_amplification": max_gain,
        "explicit_r_limit": 2.0 / rho,
        "r_limit": float("inf"),
        "unconditionally_stable": bool(max_gain <= 1.0 + 1e-12),
        "note": "纯扩散无对流项，隐式与 Crank-Nicolson 时间推进无条件稳定；"
                "四阶空间格式对周期光滑问题亦无条件稳定。显式推进作为"
                "对照的极限为 r ≤ 2/ρ。",
    }


# ---------- 摘要 ----------

def digest_of(payload) -> str:
    """结果摘要哈希。"""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True,
                   default=float).encode("utf-8")).hexdigest()
