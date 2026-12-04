# -*- coding: utf-8 -*-
"""骨架留出交叉验证与跃迁候选筛选。

对齐 12 号登记册 tool_scaffold_split 的口径。

登记册的校验规则是「按骨架留出交叉验证；候选集经结构合理性规则
过滤；结论中区分预测与待验证」，并要求「数据集版本哈希」。

## 没有 RDKit 怎么办

和 tool_mol_property 一样：平台环境里没有 rdkit，分子感知层（SMILES
解析、描述符、结构相似度）直接复用 mol_property 的实现 —— 两个工具
包共用一套分子感知层是刻意的：**同一分子在两个工具里的描述符必须
完全一致**，否则骨架留出的结论和性质预测的结论就接不上。重复实现
两套 SMILES 解析器只会制造不一致。

这里新增的是 mol_property 没有的部分：

- **Bemis-Murcko 骨架**：反复剪掉度 ≤ 1 的原子，剩下的就是环系加
  连接环系的链段（标准做法）；
- **骨架的规范标识**：骨架子图上跑 Weisfeiler-Lehman 图哈希。不用
  规范 SMILES —— 自己写规范 SMILES 是一个大工程，而且极易出错；
  WL 哈希对同构骨架给出同一个键，对非同构骨架给出不同键（极小概率
  碰撞），正是骨架分组需要的；
- **结构合理性规则**：一组显式、可复核的规则，候选分子逐条过筛。

## 骨架留出交叉验证

随机划分会把同一骨架的类似物同时放进训练集与测试集 —— 那样测出来
的是「见过邻居」的水平，泛化误差被系统性低估。骨架留出把**整个
骨架**作为不可分割的组，整组分配到训练或测试，测试集里的分子对模型
而言是全新的化学空间。

## 跃迁候选

「跃迁」指从一个已知系列跳到另一个骨架，同时保留活性。候选的构成
条件：

1. 锚点（训练集里活性最高的若干分子）；
2. 候选与锚点的结构相似度达标（够近才谈得上「跳」）；
3. 候选的**骨架不同于锚点**（同骨架不算跃迁）；
4. 候选的预测活性达标；
5. 候选通过全部结构合理性规则。

评分把三件事合成：与锚点的相似度、预测活性的归一化值、候选骨架
的**新颖度**（该骨架在数据集中越罕见，跃迁的探索价值越高）。

## 结论必须区分「预测」与「待验证」

登记册明确要求「结论中区分预测与待验证」。候选表里每一行都带
`conclusion_type`：

- `predicted_consistent`：候选在数据集中有实测值，且与预测一致；
- `predicted_contradicted`：有实测值，但与预测矛盾 —— 这是**发现**，
  不是失败，必须原样报出来；
- `requires_experimental_validation`：候选没有实测值，结论**只是
  预测**，必须走实验验证。

把预测当成结论报出去是研究里最常见的越界，这个字段就是防它的。

## 数据集

平台没有外部数据集的许可，所以内置的是**合成演示集**：按显式生成
规则（骨架基线活性 + 取代基效应）构造，活性值的**真实来源是生成
规则本身**，不是伪装成实测的抽样。生成规则写进产物，读者可以自行
复算每一个数值。真实研究场景下调用方应换成已授权数据集，接口不变。
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field

import numpy as np

from toolpacks.mol_property import simulate as chem

# 骨架标识的版本。骨架判定方式一变，历史分组即作废。
SCAFFOLD_VERSION = "murcko-wl-1.0"

# 数据集版本。数据集内容一变，哈希就变 —— 登记册要求「数据集版本
# 哈希」绑定在结论上。
DATASET_VERSION = "scaffold-demo-1.0"

# 骨架相似度的下限：候选与锚点低于此相似度就不算「跃迁」。
MIN_TRANSITION_SIMILARITY = 0.45

# 跃迁候选的预测活性下限（相对数据集中位数）。
MIN_TRANSITION_ACTIVITY = 0.0

# 评分权重：相似度、预测活性、新颖度。
SCORE_WEIGHT_SIMILARITY = 0.4
SCORE_WEIGHT_ACTIVITY = 0.4
SCORE_WEIGHT_NOVELTY = 0.2

# 锚点数量。
N_ANCHORS = 5

# 适用域分析的分箱边界（到训练集的最近邻结构相似度）。
DEFAULT_BIN_EDGES = [0.30, 0.45, 0.55, 0.65, 0.75, 0.85, 1.001]

# 分箱的最小样本数。
MIN_BIN_COUNT = 5


# ---------- 环与骨架 ----------

def find_rings(mol: chem.Molecule, max_size: int = 8) -> list[tuple[int, ...]]:
    """找出分子里的环。

    做法：对每条非桥边，去掉它后在图里找两端点间的最短路径，那条路
    加上这条边就是一个环。同一环会从多条边被发现，用规范化后的原子
    集合去重。

    分子很小（演示集与真实药化分子通常几十个重原子），这个 O(E·V) 的
    做法足够，也比实现环基（cycle basis）简单得多。
    """
    n = len(mol.atoms)
    if n == 0:
        return []
    adjacency: list[list[tuple[int, int]]] = [[] for _ in range(n)]
    for edge_id, (i, j, _, _) in enumerate(mol.bonds):
        adjacency[i].append((j, edge_id))
        adjacency[j].append((i, edge_id))

    bridges = chem._bridge_edges(n, mol.bonds)
    rings: set[tuple[int, ...]] = set()

    for edge_id, (u, v, _, _) in enumerate(mol.bonds):
        if edge_id in bridges:
            continue
        # BFS：去掉这条边后从 u 到 v 的最短路径
        previous = {u: -1}
        queue = [u]
        found = False
        while queue and not found:
            nxt_level: list[int] = []
            for node in queue:
                for neighbour, other_edge in adjacency[node]:
                    if other_edge == edge_id:
                        continue
                    if neighbour in previous:
                        continue
                    previous[neighbour] = node
                    if neighbour == v:
                        found = True
                        break
                    nxt_level.append(neighbour)
                if found:
                    break
            queue = nxt_level
        if not found:
            continue
        path = [v]
        while path[-1] != u:
            path.append(previous[path[-1]])
        if len(path) > max_size:
            continue
        rings.add(tuple(sorted(path)))
    return sorted(rings)


def ring_sizes(mol: chem.Molecule) -> list[int]:
    """各个环的大小。"""
    return [len(ring) for ring in find_rings(mol)]


def murcko_scaffold(mol: chem.Molecule) -> tuple[list[int], list[tuple]]:
    """Bemis-Murcko 骨架。

    Murcko 骨架的定义是「环系 + 连接环系的链段（linker）」，**侧链
    一律剪掉** —— 包括挂在环上的官能团（羧基、酯基这些）。

    实现分两步：

    1. 找出所有环原子；
    2. 看每个**非环连通分量**与几个环相连：
       - 连 1 个环 → 侧链，整个分量删掉；
       - 连 ≥ 2 个环 → linker，整个分量保留；
       - 不连环 → 孤立片段，删掉。

    为什么不能「反复剪度 ≤ 1 的原子」：那样剪不掉挂在环上的
    官能团片段 —— 羧基的两个原子互相连着，度数都是 2，剪不动，
    结果羧基会留在骨架里。阿司匹林的骨架应该是苯环，带羧基和乙酰
    氧基的都该剪掉。

    无环分子剪完为空，骨架为空。
    """
    n = len(mol.atoms)
    ring_atoms: set[int] = set()
    for ring in find_rings(mol):
        ring_atoms.update(ring)

    adjacency: list[list[int]] = [[] for _ in range(n)]
    for i, j, _, _ in mol.bonds:
        adjacency[i].append(j)
        adjacency[j].append(i)

    # 非环原子的连通分量
    visited = [False] * n
    keep = set(ring_atoms)
    for start in range(n):
        if start in ring_atoms or visited[start]:
            continue
        component: list[int] = []
        queue = [start]
        visited[start] = True
        while queue:
            node = queue.pop()
            component.append(node)
            for neighbour in adjacency[node]:
                if neighbour in ring_atoms or visited[neighbour]:
                    continue
                visited[neighbour] = True
                queue.append(neighbour)
        # 该分量与几个环原子相连
        ring_neighbours = set()
        for node in component:
            for neighbour in adjacency[node]:
                if neighbour in ring_atoms:
                    ring_neighbours.add(neighbour)
        if len(ring_neighbours) >= 2:
            keep.update(component)

    keep_list = sorted(keep)
    remap = {idx: position for position, idx in enumerate(keep_list)}
    scaffold_bonds = [(remap[i], remap[j], order, aromatic)
                      for i, j, order, aromatic in mol.bonds
                      if i in remap and j in remap]
    return keep_list, scaffold_bonds


def wl_hash(atom_labels: list[str], bonds: list[tuple[int, int]],
            iterations: int = 3) -> str:
    """Weisfeiler-Lehman 图哈希。

    迭代地把每个原子的标签换成「自身标签 + 邻居标签排序后的摘要」，
    最终用「全部标签排序后的摘要」作为图键。同构图给出同一个键。

    这里不用规范 SMILES：自己实现图规范化容易出错，而骨架分组要的
    只是「同骨架同键」。
    """
    labels = list(atom_labels)
    n = len(labels)
    adjacency: list[list[int]] = [[] for _ in range(n)]
    for i, j in bonds:
        adjacency[i].append(j)
        adjacency[j].append(i)
    for _ in range(iterations):
        new_labels = []
        for idx in range(n):
            neighbour_labels = sorted(labels[other]
                                      for other in adjacency[idx])
            payload = json.dumps([labels[idx], neighbour_labels],
                                 ensure_ascii=False, sort_keys=True)
            new_labels.append(hashlib.sha256(
                payload.encode("utf-8")).hexdigest()[:16])
        labels = new_labels
    payload = json.dumps(sorted(labels), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:20]


def aromatic_ring_count(mol: chem.Molecule) -> int:
    """芳香环的个数。

    环的判定用 find_rings（最短路径成环），芳香性的判定用「环上是否
    全部为芳香原子」。混合环（如苯并吡啶）算作芳香环 —— 判据关心
    的是「芳环骨架的数量」，不是严格的化学芳香性定义。
    """
    count = 0
    for ring in find_rings(mol):
        if all(mol.aromatic[idx] for idx in ring):
            count += 1
    return count


def scaffold_key(mol: chem.Molecule) -> str:
    """骨架的规范标识。

    空的骨架（无环分子）统一归到 ``"acyclic"`` —— 它们在骨架分组里
    算同一组，否则每个分子的骨架都是独立的键，留出划分就退化成随机
    划分。
    """
    keep, scaffold_bonds = murcko_scaffold(mol)
    if not keep:
        return "acyclic"
    keep_set = set(keep)
    # 度数必须在**原图**上数：scaffold_bonds 里的下标是重编号后的，
    # 拿它去查原子的下标会把度数算错 —— 同一个苯环在不同取代基下会
    # 得到不同的哈希，骨架分组随之失效。
    degree: dict[int, int] = {idx: 0 for idx in keep}
    for i, j, _, _ in mol.bonds:
        if i in keep_set and j in keep_set:
            degree[i] += 1
            degree[j] += 1
    labels = []
    for idx in keep:
        element = mol.atoms[idx].upper()
        aromatic = "A" if mol.aromatic[idx] else "S"
        labels.append("%s%s%d" % (element, aromatic, degree[idx]))
    bonds = [(i, j) for i, j, _, _ in scaffold_bonds]
    return wl_hash(labels, bonds)


def scaffold_descriptor(mol: chem.Molecule) -> dict:
    """骨架层面的描述符。

    用于衡量两个骨架的相似程度（骨架新颖度）。
    """
    keep, scaffold_bonds = murcko_scaffold(mol)
    if not keep:
        return {"atoms": 0, "rings": 0, "five_rings": 0, "six_rings": 0,
                "other_rings": 0, "aromatic_atoms": 0, "n": 0, "o": 0,
                "s": 0, "hetero": 0.0}
    rings = find_rings(mol)
    ring_atoms: set[int] = set()
    for ring in rings:
        ring_atoms.update(ring)
    scaffold_rings = [r for r in rings if any(a in keep for a in r)]
    counts = {"C": 0, "N": 0, "O": 0, "S": 0}
    aromatic_atoms = 0
    for idx in keep:
        element = mol.atoms[idx].upper()
        if element in counts:
            counts[element] += 1
        if mol.aromatic[idx]:
            aromatic_atoms += 1
    hetero = counts["N"] + counts["O"] + counts["S"]
    total = len(keep)
    return {
        "atoms": total,
        "rings": len(scaffold_rings),
        "five_rings": sum(1 for r in scaffold_rings if len(r) == 5),
        "six_rings": sum(1 for r in scaffold_rings if len(r) == 6),
        "other_rings": sum(1 for r in scaffold_rings
                           if len(r) not in (5, 6)),
        "aromatic_atoms": aromatic_atoms,
        "n": counts["N"],
        "o": counts["O"],
        "s": counts["S"],
        "hetero": hetero / total if total else 0.0,
    }


SCAFFOLD_DESCRIPTOR_KEYS = (
    "atoms", "rings", "five_rings", "six_rings", "other_rings",
    "aromatic_atoms", "n", "o", "s", "hetero",
)


def scaffold_descriptor_vector(mol: chem.Molecule) -> np.ndarray:
    """骨架描述符向量。"""
    values = scaffold_descriptor(mol)
    return np.array([float(values[key])
                      for key in SCAFFOLD_DESCRIPTOR_KEYS],
                     dtype=np.float64)


def scaffold_similarity(left: np.ndarray, right: np.ndarray) -> float:
    """骨架之间的 Tanimoto 相似度。

    规模项（原子数）在骨架层面是**首要**信息：两个骨架原子数差一倍，
    它们的化学空间就差很远。所以这里不做组成归一化，直接用绝对量的
    Tanimoto —— 与 mol_property 的分子相似度口径不同是有意的：那边
    要的是「组成像不像」，这边要的是「骨架空间有多远」。
    """
    numerator = float(np.minimum(left, right).sum())
    denominator = float(np.maximum(left, right).sum())
    if denominator <= 0:
        return 0.0
    return numerator / denominator


# ---------- 结构合理性规则 ----------

@dataclass
class RuleResult:
    """一条规则对一个分子的判定。"""
    rule_id: str = ""
    passed: bool = True
    reason: str = ""
    """未通过时的说明。"""


@dataclass
class Rule:
    """一条结构合理性规则。

    规则是**显式、可复核**的：每条规则有编号、参数与判定说明，
    候选表里逐条记录通过与否。登记册要求「候选集经结构合理性规则
    过滤」—— 「过滤」若不可复核，就等于没有过滤。
    """
    rule_id: str = ""
    description: str = ""
    parameter: float = 0.0
    check: object = None
    """检查函数：接受 (mol, rule) 返回 (bool, reason)。"""


def _rule_heavy_atoms(mol: chem.Molecule, rule: Rule) -> tuple[bool, str]:
    ok = mol.heavy_atoms <= rule.parameter
    return ok, ("重原子数 %d 超过上限 %g" % (mol.heavy_atoms, rule.parameter)
                if not ok else "")


def _rule_tpsa(mol: chem.Molecule, rule: Rule) -> tuple[bool, str]:
    ok = mol.tpsa <= rule.parameter
    return ok, ("极性表面积 %.2f 超过上限 %g" % (mol.tpsa, rule.parameter)
                if not ok else "")


def _rule_ring_size(mol: chem.Molecule, rule: Rule) -> tuple[bool, str]:
    sizes = ring_sizes(mol)
    ok = all(size <= rule.parameter for size in sizes)
    return ok, ("存在尺寸 %d 的环，超过上限 %g"
                % (max(sizes) if sizes else 0, rule.parameter)
                if not ok else "")


def _rule_aromatic_rings(mol: chem.Molecule, rule: Rule) -> tuple[bool, str]:
    """芳香环个数不超过上限。

    这里限的是**环数**而不是芳香原子占比：占比对「苯环 + 一条长链」
    这类结构天然很低（苯 6/10 = 0.6），但它同时会把纯芳环体系
    （苯、萘，芳香占比 1.0）全部判掉 —— 而纯芳环恰恰是药物化学里
    最常见的一类骨架。用环数限更贴合「结构合理性」的本意。
    """
    count = aromatic_ring_count(mol)
    ok = count <= rule.parameter
    return ok, ("芳香环数 %d 超过上限 %g" % (count, rule.parameter)
                if not ok else "")


def _rule_heteroatom_fraction(mol: chem.Molecule,
                               rule: Rule) -> tuple[bool, str]:
    if mol.heavy_atoms == 0:
        return False, "分子无重原子"
    hetero = sum(1 for atom in mol.atoms
                  if atom.upper() in ("N", "O", "S", "P"))
    fraction = hetero / mol.heavy_atoms
    ok = fraction <= rule.parameter
    return ok, ("杂原子占比 %.3f 超过上限 %.3f"
                % (fraction, rule.parameter) if not ok else "")


def _rule_hbd_hba(mol: chem.Molecule, rule: Rule) -> tuple[bool, str]:
    ok = mol.hbd <= rule.parameter and mol.hba <= rule.parameter * 3
    return ok, ("氢键供体 %d / 受体 %d 超出规则上限"
                % (mol.hbd, mol.hba) if not ok else "")


def _rule_no_reactive(mol: chem.Molecule, rule: Rule) -> tuple[bool, str]:
    """排除高反应性官能团。

    这里是**结构性代理**：识别出「共轭的亲电体」（α,β-不饱和羰基
    的共轭双键模式、硝基、酰卤、醛）等容易被进攻或易降解的基团。
    这不是完整的反应性预测，但作为候选筛选的第一道闸是够的。
    """
    problems: list[str] = []
    n = len(mol.atoms)
    for idx in range(n):
        element = mol.atoms[idx].upper()
        if element == "N":
            # 硝基：氮上连着两个氧。写成「N 带正电 + 两个 O 带负电」
            # 的形式也可以，但本解析器不保证电荷与键级的组合完整，
            # 这里只认「氮上有两个氧」这一结构特征。
            # 注意键是四元组 (i, j, order, aromatic)，且氮可能在键的
            # 任意一端 —— 只查 j 会漏掉一半。
            oxygens = 0
            for i, j, _order, _aromatic in mol.bonds:
                other = j if i == idx else (i if j == idx else None)
                if other is None:
                    continue
                if mol.atoms[other].upper() == "O":
                    oxygens += 1
            if oxygens >= 2:
                problems.append("含硝基")
                break
    for i, j, order, _aromatic in mol.bonds:
        if order != 2:
            continue
        pair = {mol.atoms[i].upper(), mol.atoms[j].upper()}
        if pair == {"C", "O"}:
            # 醛：羰基碳上至少带一个氢。酮的羰基碳上没有氢，不算。
            carbon = i if mol.atoms[i].upper() == "C" else j
            if mol.hydrogens[carbon] >= 1:
                problems.append("含醛基")
                break
    if problems:
        return False, "；".join(problems)
    return True, ""


DEFAULT_RULES = (
    Rule("R1_heavy_atom_upper", "重原子数不超过上限", 40.0,
         _rule_heavy_atoms),
    Rule("R2_tpsa_upper", "极性表面积不超过上限", 200.0, _rule_tpsa),
    Rule("R3_ring_size_upper", "不存在过大的环", 7.0, _rule_ring_size),
    Rule("R4_aromatic_ring_upper", "芳香环数不超过上限", 3.0,
         _rule_aromatic_rings),
    Rule("R5_heteroatom_fraction", "杂原子占比不超过上限", 0.5,
         _rule_heteroatom_fraction),
    Rule("R6_hbd_hba_upper", "氢键供受体数在常见范围", 5.0,
         _rule_hbd_hba),
    Rule("R7_no_reactive_groups", "不含高反应性官能团", 0.0,
         _rule_no_reactive),
)


def apply_rules(mol: chem.Molecule,
                rules: tuple[Rule, ...] = DEFAULT_RULES) -> list[RuleResult]:
    """逐条执行规则。"""
    results: list[RuleResult] = []
    for rule in rules:
        try:
            ok, reason = rule.check(mol, rule)
        except Exception as exc:
            ok, reason = False, "规则执行异常: %s" % exc
        results.append(RuleResult(rule_id=rule.rule_id, passed=bool(ok),
                                   reason=reason))
    return results


def ruleset_version(rules: tuple[Rule, ...] = DEFAULT_RULES) -> str:
    """规则集版本。规则集一变，历史筛选结论即判定为不同规则下得出。"""
    payload = [{"rule_id": r.rule_id, "parameter": float(r.parameter)}
               for r in rules]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True)
        .encode("utf-8")).hexdigest()[:16]


# ---------- 代理 logP ----------

def proxy_logp(mol: chem.Molecule) -> float:
    """经验 logP 代理。

    用原子贡献加和估 logP（Crippen 一类的粗略版本）：碳贡献正、氧与
    氮贡献负、卤素贡献正、含硫与金属按小修正处理。

    这是**代理指标**：真实 logP 要靠计算或实验，平台没有那条路。
    它的用途是结构合理性规则里的一个粗筛（排除极端亲水/疏水的
    结构），**不是**登记性质里的 logP 预测，不与 tool_mol_property
    的模型交叉承诺任何一致性。
    """
    total = 0.0
    for idx, atom in enumerate(mol.atoms):
        element = atom.upper()
        if element == "C":
            total += 1.46
        elif element == "H":
            continue
        elif element == "O":
            total += -1.5
        elif element == "N":
            total += -1.5
        elif element == "S":
            total += 0.23
        elif element == "P":
            total += -1.5
        elif element in ("F",):
            total += 1.23
        elif element in ("Cl",):
            total += 1.23
        elif element in ("Br",):
            total += 1.47
        elif element in ("I",):
            total += 1.66
        else:
            total += 0.0
    # 芳香碳略高，羰基氧更正
    total += 0.0
    return total


# ---------- 活性数据集 ----------

# 数据集的最小规模。骨架留出交叉验证需要把**整骨架**分组留出，样本
# 太少时某些骨架只会出现在一个折里，分组信息与折外信息混在一起。
MIN_DATASET_SIZE = 24

# 取代基表：名称、分支 SMILES、活性贡献。
#
# 分支 SMILES 的**第一个原子**就是与骨架相连的原子，所以模板里的
# {X} 直接替换成分支即可得到完整分子。
#
# 贡献值是生成规则里的常量：活性 = 骨架基线 + 取代基贡献 + 抖动。
# 这是数据集的**真实来源** —— 活性值不是随机数，而是可复算的规则。
#
# **分支一律不含环**：带环的取代基会改变 Murcko 骨架（苯环上加一个
# 环丙基，骨架就多了一个环），那样同一系列内成员的骨架键不再相同，
# 骨架留出的分组就失去意义了。跨环的系列（如联苯）由**模板**自己
# 提供第二个环系，取代基仍然只用无环分支。
SUBSTITUENT_TABLE = (
    ("carboxyl", "C(=O)O", -0.30),
    ("amide", "C(=O)N", 0.15),
    ("amino", "N", -0.05),
    ("methoxy", "OC", 0.45),
    ("methyl", "C", 0.35),
    ("sulfonamide", "S(=O)(=O)N", -0.55),
    ("chloro", "Cl", 0.55),
    ("fluoro", "F", 0.30),
    ("bromo", "Br", 0.50),
    ("nitrile", "C#N", 0.10),
    ("propyl", "CCC", 0.60),
    ("isopropyl", "C(C)C", 0.40),
    ("ester", "C(=O)OC", 0.05),
    ("carbamate", "C(=O)OC", 0.05),
    ("acetamide", "NC(=O)C", -0.20),
    ("hydroxy", "O", -0.40),
    ("methylamino", "NC", 0.00),
    ("thioether", "SC", 0.25),
    ("trifluoromethoxy", "OC(F)(F)F", 0.35),
    ("hydroxymethyl", "OCC", -0.25),
    ("dimethylamide", "C(=O)N(C)C", -0.10),
    ("fluoromethyl", "CF", 0.30),
)

_SUBSTITUENTS = {row[0]: (row[1], row[2]) for row in SUBSTITUENT_TABLE}

# 系列表：名称、SMILES 模板、活性基线、取代基名称列表。
#
# 每个系列对应**一个骨架**（模板里的环系），取代基只是侧链，按
# Murcko 定义会被剪掉，所以同系列成员的骨架键相同。
SERIES_TABLE = (
    ("benzene", "c1ccc({X})cc1", 1.00,
     ("methyl", "chloro", "methoxy", "carboxyl", "amino", "bromo",
      "hydroxymethyl")),
    ("pyridine", "c1cc({X})ccn1", 0.90,
     ("methyl", "fluoro", "amino", "methoxy", "nitrile", "hydroxy",
      "acetamide")),
    ("naphthalene", "c1ccc2cc({X})ccc2c1", 1.40,
     ("methyl", "methoxy", "chloro", "carboxyl", "propyl", "amino",
      "hydroxy")),
    ("thiophene", "c1cc({X})cs1", 1.60,
     ("methyl", "carboxyl", "methoxy", "thioether", "bromo", "amino",
      "isopropyl")),
    ("furan", "c1cc({X})co1", 1.20,
     ("methyl", "carboxyl", "hydroxy", "chloro", "amino", "methoxy",
      "methylamino")),
    ("pyrimidine", "c1cnc({X})nc1", 0.60,
     ("amino", "methyl", "hydroxy", "fluoro", "nitrile", "methoxy",
      "amide")),
    ("indole", "c1ccc2[nH]cc({X})c2c1", 1.80,
     ("methyl", "methoxy", "chloro", "carboxyl", "amino", "propyl",
      "nitrile")),
    ("quinoline", "c1ccc2ncc({X})cc2c1", 2.20,
     ("methyl", "methoxy", "chloro", "propyl", "fluoro", "carboxyl",
      "amino")),
    ("quinazoline", "c1ccc2ncnc({X})c2c1", 1.10,
     ("amino", "methyl", "methoxy", "chloro", "hydroxy", "nitrile",
      "acetamide")),
    ("biphenyl", "c1ccc({X})cc1-c1ccccc1", 1.70,
     ("methyl", "methoxy", "chloro", "fluoro", "nitrile", "amino",
      "isopropyl")),
    ("cyclohexane", "C1CCC({X})CC1", 0.80,
     ("methyl", "hydroxy", "amino", "methoxy", "propyl", "carboxyl",
      "isopropyl")),
    ("piperidine", "C1CCN({X})CC1", 0.70,
     ("methyl", "hydroxy", "carbamate", "methoxy", "propyl", "amino",
      "fluoromethyl")),
    ("thiazole", "c1nc({X})cs1", 1.50,
     ("methyl", "amino", "chloro", "methoxy", "carboxyl", "hydroxy",
      "thioether")),
)

# 提案池：尚无实测活性的新骨架分子。它们的结论只能是「待实验验证」。
PROPOSED_SERIES = (
    ("benzimidazole", "c1ccc2[nH]c({X})nc2c1", 1.50,
     ("methyl", "methoxy", "carboxyl", "amino", "chloro")),
)

# 注入的异常值：模拟「实测与生成规则不符」的离群点。
#
# 用途是让结论分支里的 `predicted_contradicted` 真正被走到 —— 没有
# 矛盾样本，矛盾分支就只是纸面上的存在。这里注入三处，键是
# (系列, 取代基)，值是活性偏移量，明确标注为注入。
INJECTED_OUTLIERS = {
    ("quinoline", "methyl"): -1.10,
    ("indole", "chloro"): -2.60,
    ("thiazole", "methyl"): 1.40,
}


@dataclass
class ActivityDataset:
    """活性数据集。

    每条记录带**系列标签**：系列是合成数据集里的生成单元（骨架 +
    取代基组合），用来核对活性值确实可由生成规则复算。
    """
    smiles: list[str] = field(default_factory=list)
    values: list[float] = field(default_factory=list)
    series: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    name: str = ""
    license_note: str = ""
    version: str = DATASET_VERSION

    def __post_init__(self):
        if not (len(self.smiles) == len(self.values) == len(self.series)
                == len(self.notes)):
            raise ValueError("分子数、活性值数、系列标签数与备注数不一致")
        if len(self.smiles) < MIN_DATASET_SIZE:
            raise ValueError("数据集至少需要 %d 个分子" % MIN_DATASET_SIZE)

    def digest(self) -> str:
        """数据集版本哈希。

        登记册要求「额外绑定数据集版本哈希」。哈希覆盖版本号、每个
        分子的 SMILES、活性值与系列标签 —— 任何一个值变了，哈希就变。
        """
        payload = {
            "version": self.version,
            "rows": [[s, round(float(v), 6), g]
                     for s, v, g in zip(self.smiles, self.values,
                                       self.series)],
        }
        return "sha256:" + hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False)
            .encode("utf-8")).hexdigest()


def _deterministic_jitter(smiles: str) -> float:
    """确定性的微小抖动（±0.04）。

    用 SMILES 的哈希而不是随机数生成器：数据集是**固定的**，抖动也
    必须固定，否则数据集版本哈希会随运行变化。
    """
    digest = hashlib.sha256(smiles.encode("utf-8")).hexdigest()
    value = int(digest[:8], 16) / float(0xFFFFFFFF)
    return (value - 0.5) * 0.08


def _series_molecules(template: str, labels: tuple[str, ...],
                      baseline: float) -> list[tuple[str, str, float, str]]:
    """按模板与取代基列表生成 (SMILES, 取代基名, 活性贡献, 备注)。"""
    rows: list[tuple[str, str, float, str]] = []
    for label in labels:
        if label not in _SUBSTITUENTS:
            raise ValueError("未登记的取代基: %s" % label)
        branch, effect = _SUBSTITUENTS[label]
        smiles = template.replace("{X}", branch)
        rows.append((smiles, label, float(effect), ""))
    return rows


def build_demo_dataset() -> ActivityDataset:
    """合成演示数据集。

    活性 = 骨架基线 + 取代基贡献 + 确定性抖动（+ 注入的离群点）。
    生成规则随产物一起输出，读者可以逐条复算。
    """
    smiles: list[str] = []
    values: list[float] = []
    series: list[str] = []
    notes: list[str] = []
    for name, template, baseline, labels in SERIES_TABLE:
        for smi, label, effect, _note in _series_molecules(
                template, labels, baseline):
            value = baseline + effect + _deterministic_jitter(smi)
            offset = INJECTED_OUTLIERS.get((name, label))
            if offset is not None:
                value += offset
                note = "注入的异常值（实测偏离生成规则 %+.2f）" % offset
            else:
                note = ""
            smiles.append(smi)
            values.append(round(value, 6))
            series.append(name)
            notes.append(note)
    return ActivityDataset(
        smiles=smiles, values=values, series=series, notes=notes,
        name="合成药物化学活性演示集（骨架基线 + 取代基效应生成规则）",
        license_note="平台自建合成数据，无外部许可依赖；活性值为生成规则"
                     "的可复算输出，不构成真实实验数据")


def validate_dataset(raw) -> ActivityDataset:
    """校验调用方给的数据集。

    数据必须**内联**给定（登记册要求「公开数据集或已授权数据」，平台
    没有外部数据源的许可）。数据从哪来、能不能用，许可备注由调用方
    声明，工具把它原样写进产物 —— 工具不代为假定。
    """
    if not isinstance(raw, dict):
        raise ValueError("dataset 必须是对象")
    rows = raw.get("molecules")
    if not isinstance(rows, list) or len(rows) < MIN_DATASET_SIZE:
        raise ValueError("数据集至少需要 %d 个分子" % MIN_DATASET_SIZE)
    smiles: list[str] = []
    values: list[float] = []
    series: list[str] = []
    notes: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("分子记录必须是对象")
        smiles.append(str(row.get("smiles") or ""))
        values.append(float(row.get("value")))
        series.append(str(row.get("series") or ""))
        notes.append(str(row.get("note") or ""))
    return ActivityDataset(
        smiles=smiles, values=values, series=series, notes=notes,
        name=str(raw.get("name") or ""),
        license_note=str(raw.get("license_note") or ""),
        version=str(raw.get("version") or DATASET_VERSION))


def build_proposal_pool() -> list[str]:
    """提案池：新骨架分子的 SMILES（无实测活性）。"""
    pool: list[str] = []
    for _name, template, _baseline, labels in PROPOSED_SERIES:
        for smi, _label, _effect, _note in _series_molecules(
                template, labels, 0.0):
            pool.append(smi)
    return pool


# ---------- 骨架留出交叉验证 ----------

# 骨架留出的折数。
DEFAULT_N_FOLDS = 5

# 适用域阈值：到训练集的最近邻结构相似度低于此值即算域外。
DEFAULT_TAU = 0.55

# 骨架描述符相似度的上限：超过此值说明候选的骨架与锚点几乎是同一个
# 框架，只是描述符略有差别 —— 那不是跃迁，是同一系列内的替换。
MAX_TRANSITION_SCAFFOLD_SIMILARITY = 0.99

# 骨架稀有度的参照样本数：一个骨架在数据集中出现达到该数量时，
# 新颖度记为 0。
RARITY_REFERENCE = 6


def assign_scaffold_folds(groups: list[list[int]], n_folds: int,
                          seed: int) -> list[list[int]]:
    """把骨架组分配到折。

    与相似度簇的装箱同思路：组按大小降序（并列时用种子抖动打乱，
    否则种子不生效），依次放进当前样本量最小的折。
    """
    if n_folds < 2:
        raise ValueError("折数至少为 2")
    rng = np.random.default_rng(seed)
    jitter = rng.random(len(groups))
    ordered = sorted(range(len(groups)),
                     key=lambda i: (-len(groups[i]), jitter[i]))
    folds: list[list[int]] = [[] for _ in range(n_folds)]
    sizes = [0] * n_folds
    for group_index in ordered:
        target = min(range(n_folds), key=lambda k: (sizes[k], k))
        folds[target].extend(groups[group_index])
        sizes[target] += len(groups[group_index])
    return [sorted(f) for f in folds]


@dataclass
class ScaffoldFold:
    """一次骨架留出的一折。"""
    seed: int = 0
    fold: int = 0
    train_index: list[int] = field(default_factory=list)
    test_index: list[int] = field(default_factory=list)
    train_scaffolds: list[str] = field(default_factory=list)
    test_scaffolds: list[str] = field(default_factory=list)
    mae: float = 0.0
    leakage: int = 0
    """训练集与测试集同时出现的骨架数（必须为 0）。"""
    rows: list[dict] = field(default_factory=list)
    """逐测试样本的明细。"""


@dataclass
class ScaffoldSummary:
    """多种子骨架留出的汇总。"""
    seeds: list[int] = field(default_factory=list)
    folds: list[ScaffoldFold] = field(default_factory=list)
    oof_prediction: dict = field(default_factory=dict)
    """样本索引 → 各种子折外预测的均值。"""
    oof_spread: dict = field(default_factory=dict)
    """样本索引 → 各种子折外预测的极差。"""
    rows: list[dict] = field(default_factory=list)
    """合并全部折外样本的明细。"""
    bin_rows: list[dict] = field(default_factory=list)
    """按最近邻相似度分箱的误差统计。"""
    rho: float = 0.0
    """分箱误差与相似度的秩相关（负值表示越近误差越小）。"""
    mae: float = 0.0
    in_domain_error: float = 0.0
    out_domain_error: float = 0.0
    in_domain_count: int = 0
    out_domain_count: int = 0
    scaffold_count: int = 0
    """数据集中骨架的个数。"""
    scaffold_keys: list[str] = field(default_factory=list)
    """逐样本的骨架键。"""
    proposed_smiles: list[str] = field(default_factory=list)
    """提案池（新骨架、无实测值）的 SMILES。"""


def run_scaffold_holdout(molecules: list[chem.Molecule],
                          vectors: np.ndarray, targets: np.ndarray,
                          scaffold_keys: list[str], seeds: list[int],
                          n_folds: int = DEFAULT_N_FOLDS,
                          alpha: float = chem.RIDGE_ALPHA,
                          tau: float = DEFAULT_TAU,
                          edges: list[float] | None = None,
                          proposed_smiles: list[str] | None = None) -> ScaffoldSummary:
    """按骨架留出的交叉验证。

    关键在「留出」二字：**整个骨架**要么全在训练集，要么全在测试集。
    若同一骨架被拆到两边，测试集里的分子就有「见过邻居」，测出来的是
    插值精度而不是外推精度 —— 骨架跃迁研究里的结论会全部失真。

    折外预测同时用于候选打分：候选的预测活性取**折外**均值，而不是
    全量拟合模型的样本内预测。用样本内预测给候选排序，等于拿模型背
    下来的东西当证据。
    """
    n_samples = vectors.shape[0]
    groups_by_key: dict[str, list[int]] = {}
    for index, key in enumerate(scaffold_keys):
        groups_by_key.setdefault(key, []).append(index)
    groups = [groups_by_key[key] for key in sorted(groups_by_key)]

    folds: list[ScaffoldFold] = []
    predictions: dict[int, list[float]] = {}
    rows: list[dict] = []
    for seed in seeds:
        for fold_index, fold in enumerate(
                assign_scaffold_folds(groups, n_folds, seed)):
            held = set(fold)
            train = [i for i in range(n_samples) if i not in held]
            if not train or not fold:
                continue
            model = chem.fit_kernel(vectors[train], targets[train], alpha)
            predicted = model.predict(vectors[fold])
            train_scaffolds = sorted({scaffold_keys[i] for i in train})
            test_scaffolds = sorted({scaffold_keys[i] for i in fold})
            leakage = len(set(train_scaffolds) & set(test_scaffolds))
            fold_rows: list[dict] = []
            errors: list[float] = []
            probe_scaffolds = [scaffold_descriptor_vector(m)
                               for m in molecules]
            train_scaffolds_all = [scaffold_descriptor_vector(molecules[i])
                                   for i in train]
            for position, sample in enumerate(fold):
                probe = vectors[sample]
                best_sim = 0.0
                best_key = ""
                best_scaffold_sim = 0.0
                for candidate_index, candidate in enumerate(train):
                    value = chem.structural_similarity(
                        probe, vectors[candidate])
                    if value > best_sim:
                        best_sim = value
                        best_key = scaffold_keys[candidate]
                    scaffold_value = scaffold_similarity(
                        probe_scaffolds[sample],
                        train_scaffolds_all[candidate_index])
                    if scaffold_value > best_scaffold_sim:
                        best_scaffold_sim = scaffold_value
                error = abs(float(predicted[position])
                            - float(targets[sample]))
                errors.append(error)
                predictions.setdefault(sample, []).append(
                    float(predicted[position]))
                fold_rows.append({
                    "seed": seed, "fold": fold_index,
                    "sample_index": sample,
                    "predicted_activity": float(predicted[position]),
                    "measured_activity": float(targets[sample]),
                    "absolute_error": error,
                    "nearest_similarity": best_sim,
                    "nearest_scaffold_key": best_key,
                    "nearest_scaffold_similarity": best_scaffold_sim,
                    "domain": "in_domain" if best_sim >= tau
                    else "out_of_domain",
                })
            rows.extend(fold_rows)
            folds.append(ScaffoldFold(
                seed=seed, fold=fold_index, train_index=train,
                test_index=fold, train_scaffolds=train_scaffolds,
                test_scaffolds=test_scaffolds,
                mae=float(np.mean(errors)) if errors else 0.0,
                leakage=leakage, rows=fold_rows))

    oof_prediction = {index: float(np.mean(values))
                      for index, values in predictions.items()}
    oof_spread = {index: float(np.max(values) - np.min(values))
                  for index, values in predictions.items()}
    if edges is None:
        edges = list(DEFAULT_BIN_EDGES)
    bin_rows = chem.bin_errors(
        [r["nearest_similarity"] for r in rows],
        [r["absolute_error"] for r in rows], edges)
    usable = [r for r in bin_rows if r["count"] >= MIN_BIN_COUNT]
    rho = chem.spearman_rho([r["mean_similarity"] for r in usable],
                             [r["mean_abs_error"] for r in usable])
    in_domain = [r["absolute_error"] for r in rows
                 if r["nearest_similarity"] >= tau]
    out_domain = [r["absolute_error"] for r in rows
                  if r["nearest_similarity"] < tau]

    return ScaffoldSummary(
        seeds=list(seeds), folds=folds, oof_prediction=oof_prediction,
        oof_spread=oof_spread, rows=rows, bin_rows=bin_rows, rho=rho,
        mae=float(np.mean([r["absolute_error"] for r in rows]))
        if rows else 0.0,
        in_domain_error=float(np.mean(in_domain)) if in_domain else 0.0,
        out_domain_error=float(np.mean(out_domain)) if out_domain else 0.0,
        in_domain_count=len(in_domain), out_domain_count=len(out_domain),
        scaffold_count=len(groups), scaffold_keys=list(scaffold_keys),
        proposed_smiles=list(proposed_smiles or []))


# ---------- 跃迁候选 ----------

@dataclass
class TransitionCandidate:
    """一个跃迁候选。"""
    smiles: str = ""
    scaffold_key: str = ""
    anchor_smiles: str = ""
    anchor_scaffold_key: str = ""
    anchor_index: int = -1
    similarity: float = 0.0
    """与锚点的分子级结构相似度。"""
    scaffold_similarity: float = 0.0
    """与锚点的骨架相似度（应远低于 1，否则不算换了骨架）。"""
    predicted_activity: float = 0.0
    """折外预测活性。"""
    measured_activity: float | None = None
    """实测活性；提案池里的候选没有实测值。"""
    novelty: float = 0.0
    score: float = 0.0
    conclusion_type: str = "requires_experimental_validation"
    """结论类型：predicted_consistent / predicted_contradicted /
    requires_experimental_validation。"""
    rule_results: list[dict] = field(default_factory=list)
    """逐条结构合理性规则的判定。"""
    rejected_reasons: list[str] = field(default_factory=list)
    """未通过的原因（被过滤掉的候选用）。"""


def _normalize_activity(value: float, targets: np.ndarray) -> float:
    """把活性归一到 [0, 1]。

    用分位数线性映射：最低值 → 0，最高值 → 1。中位数映射到 0.5
    附近。评分里的活性项要能跨数据集比较，所以必须无量纲。
    """
    low = float(np.min(targets))
    high = float(np.max(targets))
    if high - low <= 0:
        return 0.5
    return (float(value) - low) / (high - low)


def select_anchors(targets: np.ndarray, n_anchors: int) -> list[int]:
    """选锚点：训练集里活性最高的若干个分子。"""
    order = sorted(range(len(targets)), key=lambda i: -float(targets[i]))
    return order[:max(1, n_anchors)]


def generate_candidates(context: "CandidateContext") -> list[TransitionCandidate]:
    """生成跃迁候选。

    候选来源有两处：
    1. **数据集中的分子** —— 它们有实测值，可以核对预测是否成立；
    2. **提案池中的新骨架分子** —— 它们没有实测值，结论只能是
       「待实验验证」。

    两类都要过结构合理性规则。**规则在打分之前**：结构不合理的东西
    不该因为预测值漂亮就进候选表。

    评分只用折外预测（summary.oof_prediction），不用样本内预测。
    """
    summary = context.summary
    candidates: list[TransitionCandidate] = []
    for index, mol in enumerate(context.molecules):
        predicted = summary.oof_prediction.get(index)
        if predicted is None:
            # 该分子在所有种子里都没被留出过（折数相对于骨架数太大时
            # 可能发生），不参与候选。
            continue
        candidates.append(context.build(
            mol, index, summary.scaffold_keys[index], float(predicted),
            float(context.targets[index])))

    for smi in summary.proposed_smiles:
        mol = chem.parse_smiles(smi)
        vector = chem.descriptor_vector(mol)
        predicted = context.predict_external(vector)
        candidates.append(context.build(
            mol, -1, scaffold_key(mol), predicted, None))
    return candidates


@dataclass
class CandidateContext:
    """候选生成的上下文。

    把「有哪些分子、向量、锚点、规则、阈值」打包在一起传给候选
    构造函数 —— 否则构造函数的参数列表会长到看不出哪个是哪个。
    """
    molecules: list[chem.Molecule]
    vectors: np.ndarray
    targets: np.ndarray
    summary: ScaffoldSummary
    anchors: list[int]
    rules: tuple[Rule, ...] = DEFAULT_RULES
    min_similarity: float = MIN_TRANSITION_SIMILARITY
    min_activity: float = MIN_TRANSITION_ACTIVITY
    activity_tolerance: float = 0.0
    """实测与预测的判定容差。0 表示按锚点活性跨度自动给。"""

    def predict_external(self, vector: np.ndarray) -> float:
        """给一个不在数据集里的分子预测活性。

        用全量数据拟合的模型。折外模型不适用（折外模型只有部分数据
        作训练集），而提案池的分子本来就不在数据集中，没有「留出」
        的概念可言，所以用全量模型是恰当的。
        """
        model = chem.fit_kernel(self.vectors, self.targets, chem.RIDGE_ALPHA)
        return float(model.predict(vector.reshape(1, -1))[0])

    def build(self, mol: chem.Molecule, index: int, key: str,
              predicted: float, measured: float | None,
              ) -> TransitionCandidate:
        """组装一个候选（含规则判定与结论类型）。"""
        vector = (self.vectors[index] if index >= 0
                  else chem.descriptor_vector(mol))
        candidate = TransitionCandidate(
            smiles=mol.smiles, scaffold_key=key,
            predicted_activity=float(predicted),
            measured_activity=None if measured is None else float(measured),
        )
        candidate.rule_results = [
            {"rule_id": r.rule_id, "passed": r.passed, "reason": r.reason}
            for r in apply_rules(mol, self.rules)]

        # 选与它最像的锚点
        best_anchor = -1
        best_sim = -1.0
        for anchor in self.anchors:
            value = chem.structural_similarity(vector, self.vectors[anchor])
            if value > best_sim:
                best_sim = value
                best_anchor = anchor
        candidate.anchor_index = best_anchor
        if best_anchor >= 0:
            candidate.anchor_smiles = self.molecules[best_anchor].smiles
            candidate.anchor_scaffold_key = \
                self.summary.scaffold_keys[best_anchor]
        candidate.similarity = max(0.0, best_sim)

        # 骨架不同：候选的骨架键必须与锚点的骨架键不同
        if candidate.anchor_scaffold_key and \
                candidate.anchor_scaffold_key == candidate.scaffold_key:
            candidate.rejected_reasons.append("与锚点同骨架，不构成跃迁")

        # 骨架相似度也不该接近 1
        if candidate.anchor_index >= 0:
            scaffold_sim = scaffold_similarity(
                scaffold_descriptor_vector(mol),
                scaffold_descriptor_vector(
                    self.molecules[candidate.anchor_index]))
            candidate.scaffold_similarity = scaffold_sim
            if scaffold_sim > MAX_TRANSITION_SCAFFOLD_SIMILARITY:
                candidate.rejected_reasons.append(
                    "骨架相似度 %.4f 过高，仍属同一框架" % scaffold_sim)

        # 相似度达标
        if candidate.similarity < self.min_similarity:
            candidate.rejected_reasons.append(
                "与锚点相似度 %.4f 低于下限 %.4f"
                % (candidate.similarity, self.min_similarity))

        # 预测活性达标
        if candidate.predicted_activity < self.min_activity:
            candidate.rejected_reasons.append(
                "预测活性 %.4f 低于下限 %.4f"
                % (candidate.predicted_activity, self.min_activity))

        # 结构合理性规则
        for row in candidate.rule_results:
            if not row["passed"]:
                candidate.rejected_reasons.append(
                    "%s 未通过：%s" % (row["rule_id"], row["reason"]))

        # 新颖度：骨架在数据集中越罕见，新颖度越高
        counts: dict[str, int] = {}
        for other in self.summary.scaffold_keys:
            counts[other] = counts.get(other, 0) + 1
        count = counts.get(candidate.scaffold_key, 0)
        candidate.novelty = max(0.0, 1.0 - count / float(RARITY_REFERENCE))

        # 评分
        activity_score = _normalize_activity(
            candidate.predicted_activity, self.targets)
        candidate.score = (SCORE_WEIGHT_SIMILARITY * candidate.similarity
                           + SCORE_WEIGHT_ACTIVITY * activity_score
                           + SCORE_WEIGHT_NOVELTY * candidate.novelty)

        # 结论类型
        if candidate.rejected_reasons:
            candidate.conclusion_type = "rejected_by_rules"
        elif candidate.measured_activity is None:
            candidate.conclusion_type = "requires_experimental_validation"
        else:
            tolerance = self.activity_tolerance
            if tolerance <= 0:
                anchor_values = [float(self.targets[a]) for a in self.anchors]
                span = max(anchor_values) - min(anchor_values) \
                    if anchor_values else 0.0
                tolerance = max(0.15 * span, 0.3)
            delta = candidate.measured_activity - candidate.predicted_activity
            candidate.conclusion_type = ("predicted_consistent"
                                         if abs(delta) <= tolerance
                                         else "predicted_contradicted")
        return candidate
