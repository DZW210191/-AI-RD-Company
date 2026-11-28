# -*- coding: utf-8 -*-
"""数字基带链路仿真：BPSK + AWGN。

对齐 12 文档 tool_comm_sim 的登记口径与 08 文档第三章：
- 复基带每复符号归一：Eb = 1，Eb/N0 线性值 = 10^(db/10)，噪声方差 = 1/(2*Eb/N0)，
  因此 Es = 1（每比特 1 符号，Es = Eb），Es/N0 = Eb/N0。
- 随机源固定为 numpy.random.Generator(numpy.random.PCG64(seed))，
  种子由运行参数显式给出，不由进程派生。
- 同一 seed 下输出逐位一致（L1）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# 登记体制集合。首版仅含 BPSK。
SUPPORTED_MODULATIONS = ("BPSK",)


@dataclass
class PointResult:
    """单个信噪比点的仿真结果。"""

    modulation: str
    snr_db: float
    n_samples: int
    errors: int
    ber: float
    bits: np.ndarray
    symbols_tx: np.ndarray
    symbols_rx: np.ndarray


def rng_for(seed: int, rng_algorithm: str = "PCG64") -> np.random.Generator:
    """按登记的随机算法构造随机源。未知算法一律拒绝。"""
    algo = (rng_algorithm or "PCG64").upper()
    if algo == "PCG64":
        return np.random.Generator(np.random.PCG64(int(seed)))
    raise ValueError("未登记的随机算法: " + rng_algorithm)


def ber_measured(bits: np.ndarray, decisions: np.ndarray) -> tuple[int, float]:
    """统计错误比特数与误码率。"""
    errors = int(np.count_nonzero(bits != decisions))
    n = int(bits.size)
    return errors, (errors / n if n else 0.0)


def simulate_bpsk_awgn(snr_db: float, n_samples: int, rng: np.random.Generator,
                        noise_model: str = "awgn") -> PointResult:
    """BPSK 复基带加性高斯白噪声仿真。

    发射符号取 ±1（幅度 1，即 Eb = 1）。接收端按最近符号判决。
    噪声为复高斯，方差按每复符号归一：var = 1/(2*Eb/N0)。
    """
    if noise_model != "awgn":
        raise ValueError("未登记的噪声模型: " + str(noise_model))
    n = int(n_samples)
    if n <= 0:
        raise ValueError("n_samples 必须为正整数")

    bits = rng.integers(0, 2, size=n).astype(np.uint8)
    symbols = (2.0 * bits.astype(np.float64) - 1.0)

    if snr_db is None or math.isinf(float(snr_db)):
        # 无噪声回环：只验发射判决链路，不加噪声。
        received = symbols.copy()
    else:
        ebn0_linear = 10.0 ** (float(snr_db) / 10.0)
        if ebn0_linear <= 0:
            raise ValueError("Eb/N0 线性值必须为正")
        noise_var = 1.0 / (2.0 * ebn0_linear)
        noise = rng.normal(0.0, math.sqrt(noise_var), size=n) \
            + 1j * rng.normal(0.0, math.sqrt(noise_var), size=n)
        received = symbols + noise

    decisions = (real_of(received) >= 0).astype(np.uint8)
    errors, ber = ber_measured(bits, decisions)
    return PointResult(modulation="BPSK", snr_db=float(snr_db) if snr_db is not None
                       else float("inf"), n_samples=n, errors=errors, ber=ber,
                       bits=bits, symbols_tx=symbols, symbols_rx=received)


def real_of(x: np.ndarray) -> np.ndarray:
    """取复基带的实部。复基带 BPSK 的实部即判决量。"""
    return np.real(x)


def reference_signal(seed: int, n_samples: int = 4096) -> np.ndarray:
    """参考信号。仅由种子派生，用于 L1 逐位一致校验。"""
    rng = rng_for(seed)
    return rng.integers(0, 2, size=int(n_samples)).astype(np.uint8)


def theoretical_ber(ebn0_db: float) -> float:
    """BPSK 在 AWGN 下的理论误码率 Q(sqrt(2*Eb/N0))。

    Q(x) = 0.5 * erfc(x / sqrt(2))，与 08 文档的约定一致。
    代入后等价于 0.5 * erfc(sqrt(Eb/N0))。
    """
    if ebn0_db is None or math.isinf(float(ebn0_db)):
        return 0.0
    ebn0_linear = 10.0 ** (float(ebn0_db) / 10.0)
    if ebn0_linear <= 0:
        raise ValueError("Eb/N0 线性值必须为正")
    return 0.5 * math.erfc(math.sqrt(ebn0_linear))
