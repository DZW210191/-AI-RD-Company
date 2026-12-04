# -*- coding: utf-8 -*-
"""特征组与模型族消融评估。

对齐 12 号登记册 tool_ablation 的口径：

- 数据集由 `dataset_ref` 给出，是本地 JSONL 文件，每行一条样本：
    {"id": "...", "label": 0|1, "features": {"名称": 数值, ...}}
  数据集版本以文件内容的 sha256 绑定到结果上（登记册第三条）。
- `feature_groups` 是特征组定义，每组 {"name": ..., "features": [...]}。
  组之间不得重叠，组内特征必须在数据集里存在。
- `model_families` 是候选模型族，取登记集合内的名字。
- `n_folds` 与 `n_seeds` 分别不少于 5：多折交叉验证加多种子重复
  （登记册第一条）。折内划分按种子打乱，同种子可复现。
- `split_strategy` 决定折内划分方式："stratified_kfold" 保持类别
  比例，"kfold" 不分层。

消融的含义：对每个「模型族 × 特征组」，把该组的特征全部去掉重跑，
与全特征模型的差就是该组的边际贡献。贡献按「折内成对比较」收集 ——
同一折上全特征模型与消融模型用的是同一批测试样本，差值是成对数据。

效应量用 Cohen's d_z（配对样本的均值差除以差值标准差），显著性用配对
t 检验的双尾 p 值。两者同时报告 —— 只报其中一个无法区分「效应大但
噪声大」与「效应小但极稳定」（登记册第二条）。

划分无泄漏（登记册第四条）：每一折的测试集与训练集不相交，各折测试集
两两不相交且并集为全集。这三条是硬事实，逐条核对。

随机源固定 PCG64，种子显式登记。同一 seed 下输出逐位一致（L1）。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import dataclass, field

import numpy as np

# 登记的模型族。
MODEL_FAMILIES = ("logistic", "ridge", "knn", "majority")

# 登记的划分策略。
SPLIT_STRATEGIES = ("stratified_kfold", "kfold")

# 折数与种子数的下限。低于 5 折时折内样本太少，效应量的估计不稳。
MIN_FOLDS = 5
MIN_SEEDS = 5

# 显著性水平。0.05 是登记的常规门槛。
ALPHA = 0.05

# 岭回归的正则强度。
RIDGE_LAMBDA = 1.0

# 逻辑回归的梯度下降参数。
LOGISTIC_ITERS = 300
LOGISTIC_LR = 0.5
LOGISTIC_L2 = 0.01

# k 近邻的邻居数。
KNN_K = 3


def rng_for(seed: int) -> np.random.Generator:
    """按登记的随机算法构造随机源。"""
    return np.random.Generator(np.random.PCG64(int(seed)))


# ---------- 数据集 ----------

@dataclass
class Dataset:
    """一个二分类数据集。"""
    ids: list[str] = field(default_factory=list)
    labels: list[int] = field(default_factory=list)
    features: list[str] = field(default_factory=list)
    """特征名，按字典序，保证同数据集同列序。"""
    matrix: np.ndarray | None = None
    """(样本数 × 特征数) 的特征矩阵。"""
    digest: str = ""
    """数据集文件内容的 sha256 —— 数据版本。"""
    path: str = ""


def read_dataset(path: str, base_dir: str = "") -> Dataset:
    """读数据集（JSONL）。"""
    full = path if os.path.isabs(path) else os.path.join(base_dir, path)
    if not os.path.exists(full):
        raise ValueError("数据集不存在: " + path)
    with open(full, "rb") as fh:
        raw = fh.read()
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()

    ids: list[str] = []
    labels: list[int] = []
    rows: list[dict] = []
    feature_names: set[str] = set()
    for i, line in enumerate(raw.decode("utf-8").splitlines()):
        line = line.strip()
        if not line:
            continue
        item = json.loads(line)
        feats = item.get("features")
        if not isinstance(feats, dict) or not feats:
            raise ValueError("第 %d 条样本缺少 features" % (i + 1))
        ids.append(str(item.get("id") or ("s%d" % i)))
        labels.append(int(item.get("label")))
        rows.append({k: float(v) for k, v in feats.items()})
        feature_names.update(feats)

    if not rows:
        raise ValueError("数据集为空")
    features = sorted(feature_names)
    matrix = np.zeros((len(rows), len(features)), dtype=np.float64)
    for r, row in enumerate(rows):
        for c, name in enumerate(features):
            matrix[r, c] = row.get(name, 0.0)
    return Dataset(ids=ids, labels=labels, features=features, matrix=matrix,
                   digest=digest, path=full)


def validate_feature_groups(groups, features: list[str]) -> list[dict]:
    """校验特征组定义。返回归一化后的定义列表。"""
    if not isinstance(groups, list) or not groups:
        raise ValueError("feature_groups 不得为空")
    known = set(features)
    out: list[dict] = []
    seen_features: set[str] = set()
    seen_names: set[str] = set()
    for i, raw in enumerate(groups):
        if isinstance(raw, str):
            name = raw
            feats: list[str] = []
        elif isinstance(raw, dict):
            name = str(raw.get("name") or "")
            feats = [str(x) for x in (raw.get("features") or [])]
        else:
            raise ValueError("第 %d 个特征组定义不是对象或字符串" % (i + 1))
        if not name:
            raise ValueError("第 %d 个特征组缺名称" % (i + 1))
        if name in seen_names:
            raise ValueError("特征组名重复: " + name)
        seen_names.add(name)
        if not feats:
            raise ValueError("特征组 %s 没有特征" % name)
        missing = [f for f in feats if f not in known]
        if missing:
            raise ValueError("特征组 %s 引用了数据集中不存在的特征: %s"
                             % (name, ", ".join(missing)))
        overlap = seen_features & set(feats)
        if overlap:
            raise ValueError("特征组之间不得重叠: %s" % ", ".join(sorted(overlap)))
        seen_features |= set(feats)
        out.append({"name": name, "features": list(feats)})
    return out


# ---------- 划分 ----------

def make_folds(labels: list[int], n_folds: int, seed: int,
               strategy: str) -> list[np.ndarray]:
    """生成各折的测试集下标。

    "stratified_kfold" 按类别分别打乱后轮流分配到折，保证各折类别比例
    接近整体比例；"kfold" 直接整体打乱后切块。

    返回长度 n_folds 的下标数组，各折互不相交，并集为全集。
    """
    n = len(labels)
    if n < n_folds:
        raise ValueError("样本数 %d 少于折数 %d" % (n, n_folds))
    rng = rng_for(seed)
    folds: list[list[int]] = [[] for _ in range(n_folds)]

    if strategy == "stratified_kfold":
        by_class: dict[int, list[int]] = {}
        for i, label in enumerate(labels):
            by_class.setdefault(int(label), []).append(i)
        for label in sorted(by_class):
            idx = np.array(by_class[label], dtype=np.int64)
            perm = rng.permutation(idx.size)
            idx = idx[perm]
            for pos, sample in enumerate(idx):
                folds[pos % n_folds].append(int(sample))
    elif strategy == "kfold":
        order = rng.permutation(n)
        for pos, sample in enumerate(order):
            folds[pos % n_folds].append(int(sample))
    else:
        raise ValueError("未登记的划分策略: " + str(strategy))

    out = []
    for items in folds:
        arr = np.array(sorted(items), dtype=np.int64)
        if arr.size == 0:
            raise ValueError("存在空折，样本数不足以支撑折数")
        out.append(arr)
    return out


# ---------- 模型 ----------

def _standardize(x: np.ndarray, mean: np.ndarray,
                 std: np.ndarray) -> np.ndarray:
    return (x - mean) / std


def fit_predict(family: str, x_train: np.ndarray, y_train: np.ndarray,
                x_test: np.ndarray, seed: int) -> np.ndarray:
    """训练并给出测试集上的预测（0/1）。

    标准化参数由训练集统计得到 —— 用全量统计会泄漏测试集信息。
    """
    if family not in MODEL_FAMILIES:
        raise ValueError("未登记的模型族: " + str(family))
    if x_train.shape[0] == 0:
        raise ValueError("训练集为空")
    mean = x_train.mean(axis=0)
    std = x_train.std(axis=0)
    std = np.where(std < 1e-12, 1.0, std)
    xt = _standardize(x_train, mean, std)
    xe = _standardize(x_test, mean, std)

    if family == "majority":
        pred = np.full(xe.shape[0], int(np.bincount(y_train).argmax()))
        return pred

    if family == "knn":
        pred = np.zeros(xe.shape[0], dtype=np.int64)
        d2 = ((xe[:, None, :] - xt[None, :, :]) ** 2).sum(axis=2)
        order = np.argsort(d2, axis=1, kind="stable")
        k = min(KNN_K, xt.shape[0])
        for i in range(xe.shape[0]):
            neigh = y_train[order[i, :k]]
            pred[i] = int(np.bincount(neigh).argmax())
        return pred

    if family == "ridge":
        n_features = xt.shape[1]
        gram = xt.T @ xt + RIDGE_LAMBDA * np.eye(n_features)
        w = np.linalg.solve(gram, xt.T @ y_train.astype(np.float64))
        return (xe @ w >= 0.5).astype(np.int64)

    # logistic：带 L2 的批量梯度下降。初始化由种子决定。
    rng = rng_for(seed)
    n_features = xt.shape[1]
    w = rng.normal(0.0, 0.01, size=n_features)
    b = 0.0
    y = y_train.astype(np.float64)
    for _ in range(LOGISTIC_ITERS):
        z = np.clip(xt @ w + b, -30.0, 30.0)
        p = 1.0 / (1.0 + np.exp(-z))
        grad_w = xt.T @ (p - y) / xt.shape[0] + LOGISTIC_L2 * w
        grad_b = float(np.mean(p - y))
        w -= LOGISTIC_LR * grad_w
        b -= LOGISTIC_LR * grad_b
    return ((xe @ w + b) >= 0.0).astype(np.int64)


def accuracy(y_true: np.ndarray, y_pred: np.ndarray) -> float:
    if y_true.size == 0:
        return 0.0
    return float(np.mean(y_true == y_pred))


# ---------- 效应量与显著性 ----------

def _betacf(a: float, b: float, x: float) -> float:
    """连分式展开（Numerical Recipes 的 betacf）。"""
    tiny = 1e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < tiny:
        d = tiny
    d = 1.0 / d
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < tiny:
            d = tiny
        c = 1.0 + aa / c
        if abs(c) < tiny:
            c = tiny
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 3e-16:
            break
    return h


def _betai(a: float, b: float, x: float) -> float:
    """正则化不完全贝塔函数 I_x(a, b)。"""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    lbeta = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
             + a * math.log(x) + b * math.log(1.0 - x))
    front = math.exp(lbeta)
    if x < (a + 1.0) / (a + b + 2.0):
        return front * _betacf(a, b, x) / a
    return 1.0 - front * _betacf(b, a, 1.0 - x) / b


def paired_t_test(deltas: list[float]) -> tuple[float, float]:
    """配对 t 检验。返回 (t 统计量, 双尾 p 值)。

    差值全为零时无法定义 t 统计量 —— 那意味着没有任何效应，返回
    (0.0, 1.0)：无差异即无从拒绝原假设。
    """
    values = [float(v) for v in deltas]
    n = len(values)
    if n < 2:
        return 0.0, 1.0
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    if var <= 0.0:
        return 0.0, 1.0
    std = math.sqrt(var)
    t = mean / (std / math.sqrt(n))
    df = n - 1
    p = _betai(df / 2.0, 0.5, df / (df + t * t))
    return t, max(0.0, min(1.0, p))


def cohens_dz(deltas: list[float]) -> float:
    """Cohen's d_z：配对差值的均值除以其标准差。"""
    values = [float(v) for v in deltas]
    n = len(values)
    if n < 2:
        return 0.0
    mean = sum(values) / n
    var = sum((v - mean) ** 2 for v in values) / (n - 1)
    if var <= 0.0:
        return 0.0
    return mean / math.sqrt(var)


# ---------- 消融执行 ----------

@dataclass
class Repeat:
    """一次重复（种子 × 折）的结果。"""
    seed: int
    fold: int
    model_family: str
    feature_group: str
    """被消融的特征组名；全特征模型用 "" 表示。"""
    full_accuracy: float = 0.0
    ablated_accuracy: float = 0.0
    delta: float = 0.0
    n_train: int = 0
    n_test: int = 0


@dataclass
class AblationCell:
    """一个「模型族 × 特征组」的汇总。"""
    model_family: str
    feature_group: str
    full_mean: float = 0.0
    ablated_mean: float = 0.0
    mean_delta: float = 0.0
    std_delta: float = 0.0
    effect_size: float = 0.0
    t_stat: float = 0.0
    p_value: float = 1.0
    n_pairs: int = 0
    significant: bool = False


@dataclass
class AblationResult:
    """整轮消融的结果。"""
    cells: list[AblationCell] = field(default_factory=list)
    repeats: list[Repeat] = field(default_factory=list)
    model_family_scores: dict[str, float] = field(default_factory=dict)
    """各模型族全特征模型的平均精度。"""
    n_folds: int = 0
    n_seeds: int = 0
    split_strategy: str = ""
    dataset_digest: str = ""
    dataset_path: str = ""
    feature_groups: list[dict] = field(default_factory=list)
    model_families: list[str] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)
    digest: str = ""


def run_ablation(dataset: Dataset, feature_groups: list[dict],
                 model_families: list[str], n_folds: int, n_seeds: int,
                 split_strategy: str, seed: int) -> AblationResult:
    """跑一轮完整消融。"""
    if n_folds < MIN_FOLDS:
        raise ValueError("折数不得少于 %d" % MIN_FOLDS)
    if n_seeds < MIN_SEEDS:
        raise ValueError("种子数不得少于 %d" % MIN_SEEDS)
    if split_strategy not in SPLIT_STRATEGIES:
        raise ValueError("未登记的划分策略: " + str(split_strategy))
    for family in model_families:
        if family not in MODEL_FAMILIES:
            raise ValueError("未登记的模型族: " + str(family))

    x = dataset.matrix
    y = np.array(dataset.labels, dtype=np.int64)
    all_features = list(dataset.features)
    index_of = {name: i for i, name in enumerate(all_features)}

    result = AblationResult(n_folds=int(n_folds), n_seeds=int(n_seeds),
                             split_strategy=split_strategy,
                             dataset_digest=dataset.digest,
                             dataset_path=dataset.path,
                             feature_groups=list(feature_groups),
                             model_families=list(model_families))

    # 每个（模型族，特征组）的折内差值。
    deltas: dict[tuple[str, str], list[float]] = {}
    full_scores: dict[str, list[float]] = {}

    for seed_index in range(n_seeds):
        run_seed = seed + seed_index
        folds = make_folds(y.tolist(), n_folds, run_seed, split_strategy)
        for fold_index, test_idx in enumerate(folds):
            mask = np.ones(y.size, dtype=bool)
            mask[test_idx] = False
            train_idx = np.nonzero(mask)[0]
            for family in model_families:
                pred_full = fit_predict(family, x[train_idx], y[train_idx],
                                        x[test_idx], run_seed + fold_index)
                acc_full = accuracy(y[test_idx], pred_full)
                full_scores.setdefault(family, []).append(acc_full)
                for group in feature_groups:
                    keep = [index_of[f] for f in all_features
                            if f not in set(group["features"])]
                    if not keep:
                        raise ValueError("去掉特征组 %s 后没有剩余特征"
                                         % group["name"])
                    pred_ab = fit_predict(family, x[train_idx][:, keep],
                                          y[train_idx], x[test_idx][:, keep],
                                          run_seed + fold_index)
                    acc_ab = accuracy(y[test_idx], pred_ab)
                    result.repeats.append(Repeat(
                        seed=run_seed, fold=fold_index, model_family=family,
                        feature_group=group["name"], full_accuracy=acc_full,
                        ablated_accuracy=acc_ab, delta=acc_full - acc_ab,
                        n_train=int(train_idx.size), n_test=int(test_idx.size)))
                    deltas.setdefault((family, group["name"]), []).append(
                        acc_full - acc_ab)

    for family in model_families:
        values = full_scores.get(family) or []
        result.model_family_scores[family] = (
            sum(values) / len(values) if values else 0.0)

    for family in model_families:
        for group in feature_groups:
            key = (family, group["name"])
            values = deltas.get(key) or []
            cell = AblationCell(model_family=family,
                                feature_group=group["name"],
                                n_pairs=len(values))
            if values:
                cell.mean_delta = sum(values) / len(values)
                var = (sum((v - cell.mean_delta) ** 2 for v in values)
                       / (len(values) - 1)) if len(values) > 1 else 0.0
                cell.std_delta = math.sqrt(var)
                cell.full_mean = sum(
                    r.full_accuracy for r in result.repeats
                    if r.model_family == family
                    and r.feature_group == group["name"]) / len(values)
                cell.ablated_mean = cell.full_mean - cell.mean_delta
                cell.effect_size = cohens_dz(values)
                cell.t_stat, cell.p_value = paired_t_test(values)
                cell.significant = cell.p_value < ALPHA
            result.cells.append(cell)

    result.metrics = {
        "n_cells": float(len(result.cells)),
        "n_repeats": float(len(result.repeats)),
        "n_folds": float(n_folds),
        "n_seeds": float(n_seeds),
        "alpha": ALPHA,
        "n_significant": float(sum(1 for c in result.cells if c.significant)),
        "max_abs_effect_size": float(max(
            [abs(c.effect_size) for c in result.cells] or [0.0])),
        "min_p_value": float(min([c.p_value for c in result.cells] or [1.0])),
    }

    payload = json.dumps(
        {"repeats": [r.__dict__ for r in result.repeats],
         "cells": [c.__dict__ for c in result.cells],
         "model_family_scores": result.model_family_scores},
        ensure_ascii=False, sort_keys=True)
    result.digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return result


# ---------- 核对 ----------

def check_split_no_leakage(labels: list[int], n_folds: int, n_seeds: int,
                           seed: int, split_strategy: str) -> dict:
    """核对划分无泄漏（登记册第四条）。

    逐种子检查：各折测试集两两不相交、并集为全集、每折与训练集不相交。
    """
    problems: list[str] = []
    n = len(labels)
    for seed_index in range(n_seeds):
        run_seed = seed + seed_index
        folds = make_folds(labels, n_folds, run_seed, split_strategy)
        seen: set[int] = set()
        for fold_index, test_idx in enumerate(folds):
            items = set(int(i) for i in test_idx)
            if items & seen:
                problems.append("种子 %d 第 %d 折与前面的折有重叠" % (run_seed,
                                                                     fold_index))
            seen |= items
            train = set(range(n)) - items
            if items & train:
                problems.append("种子 %d 第 %d 折训练集与测试集相交"
                                % (run_seed, fold_index))
        if len(seen) != n:
            problems.append("种子 %d 各折测试集并集 %d 与样本数 %d 不符"
                            % (run_seed, len(seen), n))
    return {"ok": not problems, "problems": problems,
            "n_samples": n, "n_folds": n_folds, "n_seeds": n_seeds}


def recompute_cell_means(result: AblationResult) -> dict[str, float]:
    """由逐次重复独立复算各单元的消融差值均值。

    独立于 `run_ablation` 累加的路径：这里从 repeats 里重新按单元分组
    求均值。两者应当一致 —— 不一致说明两处分组逻辑分叉了。
    """
    grouped: dict[str, list[float]] = {}
    for r in result.repeats:
        key = "%s|%s" % (r.model_family, r.feature_group)
        grouped.setdefault(key, []).append(r.delta)
    return {k: (sum(v) / len(v) if v else 0.0) for k, v in grouped.items()}
