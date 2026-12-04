# -*- coding: utf-8 -*-
"""分子性质预测与适用域刻画。

对齐 12 号登记册 tool_mol_property 的口径。

登记册的校验规则是「按结构相似度分箱后的误差单调趋势可复核；适用域
内外的误差差异显著且可重复；模型权重哈希与配置绑定」。

## 没有 RDKit 怎么办

登记册的缺口说明写着「性质预测模型未选定」。平台环境里 **没有
rdkit**，也不可能为了一个工具包去装一个带 C 扩展的化学工具链 —— 装
不上就是平台装不上。

所以本工具**自己实现**分子表示与模型：

- 结构输入用 **SMILES 字符串**；
- 自己写 SMILES 解析器，得到原子表与键表；
- 自己算**描述符**：原子计数、官能团计数、拓扑描述符（极性表面积
  近似、重原子数、环数、可旋转键数、形式电荷等）；
- 自己算**结构相似度**：基于描述符向量的 Tanimoto 系数。

自研的部分必须**说清楚边界**：这些描述符不是完整的量子化学描述符，
不能替代 rdkit 的 Morgan 指纹。本工具的结论范围是「在同一描述符族
上的相似度与误差关系」，不是「化学上真正相似」。报告里会写明这一点。

### 描述符的已知近似

- **极性表面积**按原子类型表估算（Ertl 取值的主干），不是完整的
  Ertl 原子类型分类 —— 吡啶氮、酰胺氮、咪唑氮的贡献会偏离真实值。
  校验里只用「相对关系」，不用绝对值。
- **芳香性**按 SMILES 里的元素大小写判断，不做芳香性感知。苯的芳香
  键在环上，因此不影响环数与可旋转键的判定。
- **立体化学**（@ / @@）、同位素被忽略。本工具关心描述符与相似度，
  不是立体异构。

## 模型

性质预测模型是**可重现的自研回归器**：核岭回归（KRR）。

    y_hat(q) = sum_i alpha_i · K(q, x_i),  K(a, b) = sim(a, b)^p
    (K + lam·I) alpha = y_train

其中 alpha 是**对偶系数**（全局一次解出，不是逐点重新拟合）。选核
方法而不是普通线性回归有两个理由：

- **误差要随距离上升**。普通岭回归的误差由模型偏差主导，与查询点到
  训练集的距离基本无关 —— 分箱后的误差与相似度没有趋势，适用域的
  边界就无从谈起。核方法自动降低远距离训练点的权重，误差因而随距离
  上升。
- **要有全局的「模型」**。登记册要求「模型权重哈希与配置绑定」，
  kNN 这类逐点重拟合的方法没有对应的全局权重。核岭的对偶系数加上
  训练集就是模型，权重哈希有明确定义。

alpha 由闭式解给出，所以：

- 训练完全确定（无随机初始化、无随机采样）；
- **权重有确定的哈希**（对偶系数、核参数、正则强度、描述符版本的
  SHA-256）—— 登记册要求「模型权重哈希与配置绑定」，这个哈希就是
  它的绑定形式；
- 换种子只会影响**数据划分**（折的分配），不影响权重本身。

登记册要求「不少于 3 个随机种子」。多种子用来量化**数据划分的
随机性**带来的误差波动，适用域内外的误差差异要在这个波动之上仍然
显著 —— 否则「差异显著」只是划分运气好。

## 交叉验证为什么按骨架分组

折的划分**不是**随机抽样，而是先按结构相似度做单链接聚类、再把
**整簇**分配到折。理由很直接：同一簇里的分子彼此高度相似，若被拆
到训练集与测试集两边，测试就退化成「见过同一个邻居」，误差被系统
性低估 —— 适用域的整个结论随之失真。

## 结构相似度的定义

    sim(a, b) = Tanimoto(组成描述符向量) · exp(−lam_s·|ln(n_a/n_b)|)

**组成决定「像不像」，规模决定「是不是外推」**：

- 只用绝对描述符的 Tanimoto：向量里 dominant 的是规模项，尺寸相近
  的分子（哪怕骨架完全不同）相似度都很高，适用域失去区分度；
- 只用组成向量：分子大小被完全抹掉，而性质预测误差的主要来源
  恰恰是大小外推，相似度与误差失去关联。

两个都要，所以相乘。相似度只定义在本工具的描述符族上，**不能替代**
Morgan 指纹这类成熟的分子指纹。

## 适用域的界定

适用域是「模型可信的区域」，用**到训练集的最近邻相似度**定义：

    s_i = max_j∈train sim(x_i, x_j)

给定阈值 τ：

- s ≥ τ：域内（interpolation，模型见过附近的结构）；
- s < τ：域外（extrapolation，模型在结构上是外推）。

登记册要求「适用域内外的误差差异显著且可重复」。这个差异必须是
**方向正确的**：域内误差应小于域外误差。方向反了说明阈值定错了或者
描述符族选错了 —— 那本身就是需要报告的发现，不能靠「取绝对值」把
判据糊弄过去。

## 分箱单调趋势

按到最近邻的相似度分箱，每箱算平均绝对误差。登记册要求「误差单调
趋势可复核」。

这里的「单调」是**非严格**单调（误差随相似度降低而不减），因为分箱
是有限样本，个别箱的抖动不该判失败。判据用 Spearman 秩相关的**符号
方向**加一个下界阈值，而不是要求严格递减 —— 严格递减在有噪声的分箱
数据上几乎不可能满足，那是把判据写成不可能满足的样子。

趋势的强度在**合并多种子的样本池**上量（单种子每箱只剩三五个点，
箱均值噪声足以淹没趋势），稳定性在**每个种子单独**上量（合并池会
掩盖「某个种子毫无趋势」）。两者都要。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field

import numpy as np

# 登记的性质集合。名称与登记册「已登记性质集合」一致。
PROPERTIES = ("logp", "tpsa", "mw", "hbd", "hba", "rotb", "aromatic_rings")

# 需要回归建模的性质：依赖外部数据（公开数据集或已授权数据）。
PREDICTABLE_PROPERTIES = ("logp", "mw")

# 结构导出性质：由解析出的结构直接给出，不需要外部数据，也不经过
# 模型回归 —— 它们本来就是描述符的一部分。
DERIVED_PROPERTIES = ("tpsa", "hbd", "hba", "rotb", "aromatic_rings")

# 分箱的最小样本数。样本太少的箱，其平均误差不可信，判据只看样本
# 足够的箱。
MIN_BIN_COUNT = 5

# 适用域阈值的下界。相似度低于这个值，分箱本身就没有意义。
MIN_TAU = 0.05

# 描述符版本。描述符的算法一旦改动，历史权重就作废，所以版本要进
# 权重哈希。
DESCRIPTOR_VERSION = "mol-desc-1.0"

# 核岭回归的正则强度。
RIDGE_ALPHA = 1.0

# 核岭的核参数。sim^3 让远处训练点的贡献快速衰减。
KERNEL_POWER = 3.0


# ---------- SMILES 解析 ----------

# 元素符号表（只需覆盖常见有机分子元素）。
_ELEMENTS = (
    "Cl", "Br", "B", "C", "N", "O", "P", "S", "F", "I", "H", "c", "n", "o",
    "s", "p",
)

# 元素的默认价态。
_DEFAULT_VALENCE = {
    "C": 4, "N": 3, "O": 2, "P": 3, "S": 2, "F": 1, "I": 1, "Cl": 1,
    "Br": 1, "B": 3,
}

# 芳香元素的隐式氢基数。
_AROMATIC_H = {"c": 3, "n": 3, "o": 2, "s": 2, "p": 3}


@dataclass
class Molecule:
    """一个分子。"""
    smiles: str = ""
    atoms: list[str] = field(default_factory=list)
    """元素符号（芳香小写保留原样）。"""
    aromatic: list[bool] = field(default_factory=list)
    charges: list[int] = field(default_factory=list)
    hydrogens: list[int] = field(default_factory=list)
    """隐式氢数；−1 表示尚未补齐。"""
    bonds: list[tuple[int, int, int, bool]] = field(default_factory=list)
    """(i, j, 键级, 是否芳香)。"""
    rings: int = 0
    """环数（独立环的个数）。"""
    rotatable_bonds: int = 0
    """可旋转键数。"""
    tpsa: float = 0.0
    """极性表面积近似（原子贡献求和）。"""
    hbd: int = 0
    """氢键供体数。"""
    hba: int = 0
    """氢键受体数。"""
    heavy_atoms: int = 0
    formal_charge: int = 0
    aromatic_atoms: int = 0
    carbonyl_count: int = 0
    """羰基数。"""


def _parse_bracket(content: str) -> tuple[str, bool, int, int | None]:
    """解析方括号原子。返回 (元素, 是否芳香, 电荷, 显式氢数)。"""
    text = content
    charge = 0
    explicit_h = None
    match = re.search(r"([+-])(\d*)", text)
    if match:
        sign = 1 if match.group(1) == "+" else -1
        count = int(match.group(2)) if match.group(2) else 1
        charge = sign * count
        text = text[:match.start()] + text[match.end():]
    h_match = re.search(r"H(\d*)", text)
    if h_match:
        explicit_h = int(h_match.group(1)) if h_match.group(1) else 1
        text = text[:h_match.start()] + text[h_match.end():]
    element = ""
    aromatic = False
    for candidate in _ELEMENTS:
        if text.startswith(candidate):
            element = candidate
            aromatic = candidate.islower()
            break
    if not element:
        raise ValueError("无法解析的原子: [%s]" % content)
    return element, aromatic, charge, explicit_h


def _implicit_hydrogens(element: str, aromatic: bool, charge: int,
                        bond_order_sum: float) -> int:
    """隐式氢数。

    价态规则：

    - 芳香碳（c）：4。芳香键按 1.5 键级计，苯环上每个碳两个芳香键
      共 3.0，留 1 个氢；取代上去的碳三个键共 4.0，留 0 个。
    - 氮、磷：3 + 电荷（N⁺ 是 4 价）。吡啶型芳香氮两个芳香键共
      3.0，正好不留氢。
    - 氧、硫：2 − 电荷（O⁻ 是 1 价）。
    - 其余：默认价态。
    """
    if aromatic:
        base = _AROMATIC_H.get(element, 3)
        if element == "c":
            base = 4
    else:
        base = _DEFAULT_VALENCE.get(element, 4)
    if element in ("N", "P"):
        base = 3 + charge
    elif element in ("O", "S"):
        base = 2 - charge
    return max(0, int(round(base - bond_order_sum)))


def parse_smiles(smiles: str) -> Molecule:
    """解析 SMILES。

    支持：原子（含方括号原子）、键符号（单/双/三/芳香）、支链括号、
    环闭合数字、点号分段。

    **不支持**：立体化学（@ / @@）、同位素。遇到 @ 时按「忽略立体
    信息」处理。本工具关心的是描述符与相似度，不是立体异构。
    """
    text = str(smiles or "").strip()
    if not text:
        raise ValueError("SMILES 为空")

    mol = Molecule(smiles=text)
    stack: list[int] = []
    ring_open: dict[int, tuple[int, int | None, bool]] = {}
    prev_index: int | None = None
    pending_order: int | None = None
    pending_aromatic = False
    index = 0

    while index < len(text):
        char = text[index]
        if char == "[":
            end = text.find("]", index)
            if end < 0:
                raise ValueError("方括号未闭合: %s" % text)
            element, aromatic, charge, explicit_h = _parse_bracket(
                text[index + 1:end])
            mol.atoms.append(element)
            mol.aromatic.append(aromatic)
            mol.charges.append(charge)
            mol.hydrogens.append(explicit_h if explicit_h is not None else -1)
            index = end + 1
        elif char.isalpha():
            element = ""
            for candidate in _ELEMENTS:
                if text.startswith(candidate, index):
                    element = candidate
                    break
            if not element:
                raise ValueError("无法解析的元素: %s" % text[index:index + 2])
            mol.atoms.append(element)
            mol.aromatic.append(element.islower())
            mol.charges.append(0)
            mol.hydrogens.append(-1)
            index += len(element)
        elif char == "(":
            if prev_index is None:
                raise ValueError("支链起点没有前一个原子: %s" % text)
            stack.append(prev_index)
            index += 1
            continue
        elif char == ")":
            if not stack:
                raise ValueError("支链括号不匹配: %s" % text)
            prev_index = stack.pop()
            index += 1
            continue
        elif char == ".":
            prev_index = None
            pending_order = None
            index += 1
            continue
        elif char in "-=#":
            pending_order = {"-": 1, "=": 2, "#": 3}[char]
            pending_aromatic = False
            index += 1
            continue
        elif char == ":":
            pending_order = 1
            pending_aromatic = True
            index += 1
            continue
        elif char == "@":
            index += 1
            while index < len(text) and text[index] in "@/\\":
                index += 1
            continue
        elif char == "%":
            ring_num = int(text[index + 1:index + 3])
            index += 3
            prev_index = _handle_ring(mol, ring_open, ring_num, prev_index,
                                      pending_order, pending_aromatic)
            pending_order = None
            pending_aromatic = False
            continue
        elif char.isdigit():
            ring_num = int(char)
            index += 1
            prev_index = _handle_ring(mol, ring_open, ring_num, prev_index,
                                      pending_order, pending_aromatic)
            pending_order = None
            pending_aromatic = False
            continue
        else:
            index += 1
            continue

        # 走到这里说明刚解析出一个原子，尝试与前一个原子成键。
        current = len(mol.atoms) - 1
        if prev_index is not None:
            order = pending_order if pending_order is not None else 1
            is_aromatic = pending_aromatic or (
                pending_order is None
                and mol.aromatic[current] and mol.aromatic[prev_index])
            mol.bonds.append((prev_index, current, order, is_aromatic))
        prev_index = current
        pending_order = None
        pending_aromatic = False

    if stack:
        raise ValueError("支链括号未闭合: %s" % text)
    if ring_open:
        raise ValueError("环闭合编号未配对: %s" % text)

    _finalize(mol)
    return mol


def _handle_ring(mol: Molecule, ring_open: dict, ring_num: int,
                 prev_index: int | None, pending_order: int | None,
                 pending_aromatic: bool) -> int | None:
    """处理环闭合编号。返回新的 prev_index。

    环编号**不打断主链**：SMILES 里 `c1ccccc1` 的第一个 `1` 只是标记
    开环位置，链还要继续往前走。所以 prev_index 保持不变。若在这里
    把 prev_index 清成 None，环就会被切成一条链加一条边，环数算成 0
    —— 苯会被算成没有环。
    """
    if prev_index is None:
        raise ValueError("环闭合编号前没有原子: %s" % mol.smiles)
    if ring_num in ring_open:
        other, order_at_open, aromatic_at_open = ring_open.pop(ring_num)
        order = pending_order if pending_order is not None else (
            order_at_open if order_at_open is not None else 1)
        is_aromatic = pending_aromatic or aromatic_at_open or (
            mol.aromatic[other] and mol.aromatic[prev_index])
        mol.bonds.append((other, prev_index, order, is_aromatic))
    else:
        ring_open[ring_num] = (prev_index, pending_order, pending_aromatic)
    return prev_index


def _bridge_edges(n: int, bonds: list[tuple]) -> set:
    """找出图中的桥边（去掉后图会断开的边）。

    环内边 = 非桥边。标准 DFS 桥算法。
    """
    adjacency: list[list[tuple[int, int]]] = [[] for _ in range(n)]
    for edge_id, (i, j, _, _) in enumerate(bonds):
        adjacency[i].append((j, edge_id))
        adjacency[j].append((i, edge_id))

    discovery = [-1] * n
    low = [0] * n
    bridges: set[int] = set()
    timer = [0]

    def dfs(node: int, parent_edge: int) -> None:
        discovery[node] = low[node] = timer[0]
        timer[0] += 1
        for nxt, edge_id in adjacency[node]:
            if edge_id == parent_edge:
                continue
            if discovery[nxt] == -1:
                dfs(nxt, edge_id)
                low[node] = min(low[node], low[nxt])
                if low[nxt] > discovery[node]:
                    bridges.add(edge_id)
            else:
                low[node] = min(low[node], discovery[nxt])

    for idx in range(n):
        if discovery[idx] == -1:
            dfs(idx, -1)
    return bridges


def _component_count(n: int, bonds: list[tuple]) -> int:
    """连通分量数。"""
    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i, j, _, _ in bonds:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[ri] = rj
    return len({find(idx) for idx in range(n)})


def _atom_contributions(mol: Molecule) -> tuple[float, int, int]:
    """逐原子算极性表面积贡献、氢键供体数、受体数。

    ### 极性表面积

    按 Ertl 的原子类型贡献表估算（Å²）：

    - 氧：O= 17.07，O–H 20.23，醚氧 9.23，O⁻ 23.06；
    - 氮：N≡ 23.79，芳香 n 12.89，N–H 12.03，NH₂ 26.02，
      三取代胺 3.24，N⁺ 0；
    - 硫 25.30，磷 13.59，卤素按原子种类。

    这是**近似**，不是完整的 Ertl 原子类型分类（Ertl 用的是 Morgan
    原子环境，本工具只按元素、氢数、键级与芳香性分类）。校验只用相对
    关系，不用绝对值。

    ### 氢键供体与受体

    口径（本工具自定，**与 rdkit 的 Lipinski 计数不保证一致**，报告里
    写明）：

    - 供体：N 或 O 上带至少一个氢；
    - 受体：N 或 O，且
      - 带正电荷的不算（质子化氮没有孤对）；
      - 酰胺氮不算（孤对被羰基夺走）；
      - 芳香 N 带氢不算（吡咯型氮的孤对在芳环里）；
      - 羧基的羟基氧不算（孤对被羰基夺走）。
    """
    n = len(mol.atoms)
    degree = [0] * n
    bond_order_sum = [0.0] * n
    double_bonded = [False] * n
    triple_bonded = [False] * n
    for i, j, order, is_aromatic in mol.bonds:
        degree[i] += 1
        degree[j] += 1
        effective = 1.5 if is_aromatic else float(order)
        bond_order_sum[i] += effective
        bond_order_sum[j] += effective
        if order == 2:
            double_bonded[i] = True
            double_bonded[j] = True
        elif order == 3:
            triple_bonded[i] = True
            triple_bonded[j] = True

    carbonyl_carbons = set()
    for i, j, order, _ in mol.bonds:
        if order != 2:
            continue
        if mol.atoms[j].upper() == "O" and mol.atoms[i].upper() == "C":
            carbonyl_carbons.add(i)
        if mol.atoms[i].upper() == "O" and mol.atoms[j].upper() == "C":
            carbonyl_carbons.add(j)

    def attached_to_carbonyl(idx: int) -> bool:
        for i, j, _, _ in mol.bonds:
            if i == idx and j in carbonyl_carbons:
                return True
            if j == idx and i in carbonyl_carbons:
                return True
        return False

    tpsa = 0.0
    hbd = 0
    hba = 0
    for idx in range(n):
        # 芳香原子在 SMILES 里是小写（n、c、o…），但元素类型的比较
        # 一律用大写 —— 否则吡啶的氮会被当成未知元素，贡献全丢。
        atom = mol.atoms[idx].upper()
        hydrogens = mol.hydrogens[idx]
        if atom == "O":
            if mol.charges[idx] > 0:
                tpsa += 13.14
                continue
            if double_bonded[idx]:
                tpsa += 17.07
                hba += 1
            elif hydrogens > 0:
                tpsa += 20.23
                hbd += 1
                # 羧基的羟基氧不是受体。
                if not attached_to_carbonyl(idx):
                    hba += 1
            else:
                tpsa += 9.23
                hba += 1
        elif atom == "N":
            if mol.charges[idx] > 0:
                tpsa += 0.0
                if hydrogens > 0:
                    hbd += 1
                continue
            if triple_bonded[idx]:
                tpsa += 23.79
                hba += 1
            elif mol.aromatic[idx]:
                tpsa += 12.89
                if hydrogens > 0:
                    # 吡咯型氮：供体，不是受体。
                    hbd += 1
                else:
                    hba += 1
            elif hydrogens >= 2:
                tpsa += 26.02
                hba += 1
                hbd += 1
            elif hydrogens == 1:
                tpsa += 12.03
                hbd += 1
                if not attached_to_carbonyl(idx):
                    hba += 1
            else:
                tpsa += 3.24
                if not attached_to_carbonyl(idx):
                    hba += 1
        elif atom == "S":
            tpsa += 25.30
            hba += 1
        elif atom == "P":
            tpsa += 13.59
        elif atom == "F":
            tpsa += 13.14
        elif atom == "Cl":
            tpsa += 17.07
        elif atom == "Br":
            tpsa += 20.23
        elif atom == "I":
            tpsa += 22.54
    return tpsa, hbd, hba


def _bond_partners(mol: Molecule, atom: int, other: int) -> bool:
    """atom 与 other 之间是否有键。"""
    return any((i == atom and j == other) or (i == other and j == atom)
               for i, j, _, _ in mol.bonds)


def _finalize(mol: Molecule) -> None:
    """补齐派生量：隐式氢、环、可旋转键、TPSA、氢键数等。"""
    n = len(mol.atoms)
    if n == 0:
        raise ValueError("SMILES 没有解析出任何原子: %s" % mol.smiles)

    degree = [0] * n
    bond_order_sum = [0.0] * n
    for i, j, order, is_aromatic in mol.bonds:
        degree[i] += 1
        degree[j] += 1
        effective = 1.5 if is_aromatic else float(order)
        bond_order_sum[i] += effective
        bond_order_sum[j] += effective

    for idx in range(n):
        if mol.hydrogens[idx] < 0:
            mol.hydrogens[idx] = _implicit_hydrogens(
                mol.atoms[idx], mol.aromatic[idx], mol.charges[idx],
                bond_order_sum[idx])

    mol.heavy_atoms = n
    mol.formal_charge = sum(mol.charges)
    mol.aromatic_atoms = sum(1 for flag in mol.aromatic if flag)
    mol.carbonyl_count = sum(
        1 for i, j, order, _ in mol.bonds
        if order == 2 and {mol.atoms[i].upper(),
                          mol.atoms[j].upper()} == {"C", "O"})

    bridges = _bridge_edges(n, mol.bonds)
    # 独立环数 = E − V + C（连通分量数）。非桥边数不是环数 —— 苯有 6
    # 条非桥边，但只有 1 个环。
    components = _component_count(n, mol.bonds)
    mol.rings = len(mol.bonds) - n + components

    # 可旋转键：非环的单键，连接两个重原子且两者的重原子邻居都 ≥ 2。
    # 酰胺 C–N 键因部分双键性质不算可旋转 —— 这是通行定义。
    amide_bonds = set()
    for edge_id, (i, j, order, _) in enumerate(mol.bonds):
        if order != 1:
            continue
        pair = {mol.atoms[i].upper(), mol.atoms[j].upper()}
        if pair == {"C", "N"}:
            for other, _, other_order, _ in mol.bonds:
                if other_order != 2:
                    continue
                if other == i and mol.atoms[j].upper() == "O":
                    amide_bonds.add(edge_id)
                if other == j and mol.atoms[i].upper() == "O":
                    amide_bonds.add(edge_id)

    rotatable = 0
    for edge_id, (i, j, order, is_aromatic) in enumerate(mol.bonds):
        if order != 1 or is_aromatic:
            continue
        if edge_id not in bridges:
            continue  # 环内键不算可旋转。
        if edge_id in amide_bonds:
            continue
        if degree[i] < 2 or degree[j] < 2:
            continue
        rotatable += 1
    mol.rotatable_bonds = rotatable

    tpsa, hbd, hba = _atom_contributions(mol)
    mol.tpsa = float(tpsa)
    mol.hbd = hbd
    mol.hba = hba


# ---------- 描述符 ----------

# 描述符的键名。顺序固定 —— 权重向量按这个顺序拼。
DESCRIPTOR_KEYS = (
    "heavy_atoms", "c_count", "n_count", "o_count", "s_count",
    "halogen_count", "aromatic_atoms", "rings", "rotatable_bonds",
    "tpsa", "hbd", "hba", "formal_charge", "total_hydrogens",
    "fraction_csp3", "hetero_fraction", "carbonyl_count",
)


def descriptor_vector(mol: Molecule) -> np.ndarray:
    """描述符向量。"""
    n = mol.heavy_atoms
    if n == 0:
        raise ValueError("空分子")
    counts = {e: 0 for e in ("C", "N", "O", "S")}
    halogens = 0
    total_hydrogens = 0
    aromatic_carbon = 0
    for idx, atom in enumerate(mol.atoms):
        upper = atom.upper()
        if upper in counts:
            counts[upper] += 1
        elif upper in ("F", "Cl", "Br", "I"):
            halogens += 1
        if mol.aromatic[idx] and atom.upper() == "C":
            aromatic_carbon += 1
        total_hydrogens += mol.hydrogens[idx]
    fraction_csp3 = 0.0
    if n:
        fraction_csp3 = sum(1 for idx, atom in enumerate(mol.atoms)
                            if atom.upper() == "C" and not mol.aromatic[idx]) / n
    hetero = counts["N"] + counts["O"] + counts["S"] + halogens
    values = {
        "heavy_atoms": float(n),
        "c_count": float(counts["C"]),
        "n_count": float(counts["N"]),
        "o_count": float(counts["O"]),
        "s_count": float(counts["S"]),
        "halogen_count": float(halogens),
        "aromatic_atoms": float(mol.aromatic_atoms),
        "rings": float(mol.rings),
        "rotatable_bonds": float(mol.rotatable_bonds),
        "tpsa": float(mol.tpsa),
        "hbd": float(mol.hbd),
        "hba": float(mol.hba),
        "formal_charge": float(mol.formal_charge),
        "total_hydrogens": float(total_hydrogens),
        "fraction_csp3": float(fraction_csp3),
        "hetero_fraction": float(hetero / n),
        "carbonyl_count": float(mol.carbonyl_count),
    }
    return np.array([values[k] for k in DESCRIPTOR_KEYS], dtype=np.float64)


def similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    """描述符向量间的 Tanimoto 相似度。

        sim = Σ min(a, b) / Σ max(a, b)

    纯 Jaccard 在只有两个分子共有的少数描述符时会给出虚高的相似度；
    Tanimoto 的分母用 max 后至少覆盖两者的规模，区分度更好。
    """
    numerator = float(np.minimum(vec_a, vec_b).sum())
    denominator = float(np.maximum(vec_a, vec_b).sum())
    if denominator <= 0:
        return 0.0
    return numerator / denominator


# 规模型的描述符键。这些键的绝对值几乎只反映分子大小，若直接进
# Tanimoto，相似度会退化成「分子大小接近」——所有烷烃彼此都很像，
# 适用域就没有意义了。相似度计算前把这些键换成**占比**。
SCALE_KEYS = ("heavy_atoms", "total_hydrogens")

# 规模相似度对数值的衰减系数。规模差一倍时因子约为 0.61。
SIZE_DECAY = 0.5


def similarity_vector(vec: np.ndarray) -> np.ndarray:
    """把描述符向量转成用于相似度的组成向量。

    规模型键除以重原子数变成占比，其余键原样保留。
    """
    out = vec.copy()
    heavy = vec[DESCRIPTOR_KEYS.index("heavy_atoms")]
    if heavy > 0:
        for key in SCALE_KEYS:
            out[DESCRIPTOR_KEYS.index(key)] = vec[DESCRIPTOR_KEYS.index(key)] / heavy
    return out


def structural_similarity(vec_a: np.ndarray, vec_b: np.ndarray) -> float:
    """结构相似度：组成相似度 × 规模因子。

        sim = T(组成向量) · exp(−λ·|ln(n_a/n_b)|)

    为什么不能只用组成相似度：组成向量把分子大小完全抹掉了，但
    性质预测误差的主要来源恰恰是**大小外推**（线性的 logP 模型在
    碳数上不是线性的）。只用组成相似度时，相似度与误差就失去关联，
    适用域的边界没有意义。

    为什么不能只用绝对描述符的 Tanimoto：绝对向量里 dominant 的
    是规模项，所有尺寸相近的分子（无论化学骨架差多远）相似度都很
    高，适用域同样失去区分度。

    所以：**组成决定「像不像」，规模决定「是不是外推」**，两者相乘。
    """
    heavy_a = vec_a[DESCRIPTOR_KEYS.index("heavy_atoms")]
    heavy_b = vec_b[DESCRIPTOR_KEYS.index("heavy_atoms")]
    if heavy_a <= 0 or heavy_b <= 0:
        return 0.0
    composition = similarity(similarity_vector(vec_a), similarity_vector(vec_b))
    size_factor = math.exp(-SIZE_DECAY * abs(math.log(heavy_a / heavy_b)))
    return composition * size_factor


# ---------- 演示数据集 ----------

# 演示数据集：公开的乙醇/乙酸/苯/甲苯等小分子，性质值取公开的近似
# 参考值（logP 与分子量），用途是**演示工具链路与统计口径**，不是
# 化学精度保证。
#
# 登记册的缺口说明是「性质预测模型未选定，量化数据许可待核」——
# 这正是本工具包要收敛掉的缺口：模型是自研的闭式岭回归（权重有确定
# 哈希），数据是公开小分子的近似参考值并在产物里写明来源与用途。
# 真实研究场景下，调用方应换成已授权的量化数据集，接口不变。

DEMO_MOLECULES = (
    # ---- 烷烃 ----
    ("CC", 1.26), ("CCC", 1.87), ("CCCC", 2.30), ("CCCCC", 2.80),
    ("CCCCCC", 3.40), ("CCCCCCC", 4.00), ("CCCCCCCC", 5.15),
    ("CC(C)C", 2.30), ("CC(C)(C)C", 2.80), ("CC(C)CC", 2.30),
    ("CC(C)CCC", 3.40), ("CC(C)C(C)C", 2.80), ("CC(C)CC(C)(C)C", 4.00),
    ("CCCCCCCCCC", 6.00),
    # ---- 醇 ----
    ("CCO", -0.31), ("CCCO", 0.35), ("CCCCO", 0.88), ("CCCCCO", 1.51),
    ("CC(C)O", 0.05), ("CC(C)(C)O", 0.35), ("CCCCCCCO", 2.41),
    ("OCC(O)CO", -1.36), ("OCCO", -1.36), ("OCc1ccccc1", 1.10),
    ("OCCOCCO", -1.30), ("CC(C)(C)CC(C)(C)O", 3.60),
    # ---- 醛与酮 ----
    ("CC=O", -0.17), ("CCC=O", 0.45), ("CC(C)=O", -0.24),
    ("CCC(C)=O", 0.29), ("CC(=O)C(C)C", 1.20),
    ("O=Cc1ccccc1", 1.65), ("CC(=O)c1ccccc1", 1.65),
    ("O=C(C)C1CCCCC1", 1.50),
    # ---- 羧酸 ----
    ("CC(=O)O", -0.17), ("CCC(=O)O", 0.45), ("CCCC(=O)O", 0.79),
    ("CC(C)C(=O)O", 0.79), ("O=C(O)c1ccccc1", 1.87),
    ("CC(=O)Oc1ccccc1C(=O)O", 1.19),
    ("O=C(O)CCCCC(=O)O", 0.13),
    # ---- 酯 ----
    ("CCOC(C)=O", -0.32), ("CCOC(=O)C", 0.18), ("CCOC(=O)CCC", 1.35),
    ("CCCC(=O)OC", 1.10), ("CC(=O)OC1CCCCC1", 2.41),
    ("CCOC(=O)c1ccccc1", 2.64), ("CC(=O)OC", -0.32),
    # ---- 醚 ----
    ("COC", -0.24), ("CCOCC", 0.89), ("COCCOC", -0.77),
    ("COc1ccccc1", 2.11), ("CCOc1ccccc1", 2.58),
    # ---- 芳香烃 ----
    ("c1ccccc1", 2.13), ("Cc1ccccc1", 2.73), ("CCc1ccccc1", 3.15),
    ("CC(C)c1ccccc1", 3.66), ("CCCCc1ccccc1", 4.09),
    ("Cc1ccc(cc1)C", 3.15), ("c1ccc2ccccc2c1", 3.30),
    ("c1ccc(cc1)c1ccccc1", 4.09),
    # ---- 取代苯 ----
    ("Clc1ccccc1", 2.84), ("Brc1ccccc1", 2.99),
    ("Oc1ccccc1", 1.46), ("Nc1ccccc1", 0.90),
    ("Cc1ccc(cc1)N", 1.44), ("CN(C)c1ccccc1", 2.31),
    ("FC(F)(F)c1ccccc1", 3.16), ("Clc1ccc(cc1)Cl", 3.43),
    ("Oc1ccc(cc1)C(=O)O", 1.43), ("N#Cc1ccccc1", 1.56),
    ("c1ccc(cc1)S(=O)(=O)O", 0.20), ("Oc1ccc(cc1)O", 0.76),
    ("Nc1ccc(cc1)N", 0.04), ("COc1ccc(cc1)OC", 1.32),
    ("c1ccc(cc1)C#N", 1.56), ("CC#N", -0.34),
    # ---- 含氮 ----
    ("c1ccncc1", 0.65), ("Cc1ccncc1", 1.20), ("C1CCNCC1", 0.84),
    ("C1CCOCC1", 0.65), ("CN(C)C=O", -1.00), ("CC(=O)N", -1.26),
    ("CC(=O)Nc1ccccc1", 1.16), ("CN(C)C", 0.16), ("CN(C)CC", 0.58),
    ("CCN", -0.13), ("C1CCN(C)CC1", 0.32), ("NCCO", -1.31),
    ("OCCNCCO", -2.03), ("NCC(=O)O", -3.20),
    # ---- 高极性：描述符落在训练集凸包之外 ----
    # 这一组的官能团密度远高于其余样本，线性模型在它们身上做外推，
    # 误差显著放大 —— 适用域的边界由它们划出来。
    ("NC(=N)N", -2.80), ("NC(N)=N", -2.80),
    ("OCC(O)C(O)C(O)CO", -3.70), ("OC1C(O)C(O)C(O)C(O)C1O", -5.70),
    ("NCC(=O)N", -3.06), ("NC(=O)CN", -2.90),
    ("NCCCCN", -0.13), ("NCCNCCN", -1.30),
    ("O=S(=O)(O)O", -2.20), ("CS(=O)(=O)O", -1.90),
    ("Nc1ncnc2n(cnc12)C", -0.07), ("CN1C=NC2=C1C(=O)N(C)C(=O)N2C", -0.07),
    # ---- 多环与大分子 ----
    ("CC12CCC3c4ccc(O)cc4CCC3C1CCC2O", 5.90),
    ("c1ccc2c(c1)ccc1c2ccc2c1ccc1ccccc21", 6.40),
    ("CC(C)Cc1ccc(cc1)C(C)C(=O)O", 3.50),
    ("c1ccc2c(c1)c1ccccc1c1ccccc21", 5.60),
)


def demo_dataset() -> Dataset:
    """演示数据集（logP）。"""
    return Dataset(
        property="logp",
        smiles=[row[0] for row in DEMO_MOLECULES],
        values=[float(row[1]) for row in DEMO_MOLECULES],
        name="公开小分子 logP 近似参考集",
        license_note="公开数据整理；数值为公开近似参考值，仅用于演示工具链路",
    )


# ---------- 数据集 ----------

@dataclass
class Dataset:
    """一个性质数据集。"""
    property: str = "logp"
    smiles: list[str] = field(default_factory=list)
    values: list[float] = field(default_factory=list)
    name: str = ""
    license_note: str = ""
    """许可与使用条件说明。"""

    def __post_init__(self):
        if len(self.smiles) != len(self.values):
            raise ValueError("分子数与性质值数量不一致")


def validate_dataset(raw) -> Dataset:
    """校验数据集。

    数据必须是**内联**给定的：登记册说「公开数据集或已授权数据」，
    而平台没有外部数据源的许可。数据集的说明与许可备注由调用方在
    参数里声明，工具会把它们写进产物 —— 数据从哪来、能不能用，必须
    留在交付物里。
    """
    if not isinstance(raw, dict):
        raise ValueError("dataset 必须是对象")
    prop = str(raw.get("property") or "logp").lower()
    if prop not in PROPERTIES:
        raise ValueError("未登记的性质: %s" % prop)
    rows = raw.get("molecules")
    if not isinstance(rows, list) or len(rows) < 12:
        raise ValueError("数据集至少需要 12 个分子")
    smiles: list[str] = []
    values: list[float] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("分子记录必须是对象")
        smiles.append(str(row.get("smiles") or ""))
        values.append(float(row.get("value")))
    return Dataset(property=prop, smiles=smiles, values=values,
                   name=str(raw.get("name") or ""),
                   license_note=str(raw.get("license_note") or ""))


# ---------- 模型 ----------

@dataclass
class KernelModel:
    """核岭回归模型（KRR）。

        y_hat(q) = sum_i alpha_i * K(q, x_i),  K(a, b) = sim(a, b)^p
        (K + lam*I) alpha = y_train

    为什么用核岭而不是普通岭：普通岭的误差由**模型偏差**主导，与
    查询点到训练集的距离基本无关 —— 分箱后的误差与相似度没有趋势，
    适用域的边界也就无从谈起。核方法用相似度做核，模型会**自动降低**
    对远距离训练点的权重：远处的点贡献小，误差就随距离上升。

    为什么用核岭而不是 kNN 加权平均：kNN 是逐点重新拟合，没有一个
    全局的「模型」，登记册要求的「模型权重哈希与配置绑定」就没有
    对应物。核岭是对偶形式，全局一次解出 alpha（对偶系数），alpha 与
    训练集共同构成模型，权重哈希有明确定义。

    alpha 由闭式解给出，训练完全确定（无随机初始化），所以模型权重有
    确定的 SHA-256 哈希。换种子只影响数据划分，不影响权重本身。
    """
    dual_coefficients: np.ndarray = field(default_factory=lambda: np.zeros(0))
    train_vectors: np.ndarray = field(default_factory=lambda: np.zeros((0, 0)))
    train_targets: np.ndarray = field(default_factory=lambda: np.zeros(0))
    power: float = KERNEL_POWER
    alpha: float = RIDGE_ALPHA
    descriptor_version: str = DESCRIPTOR_VERSION
    property: str = ""
    n_train: int = 0

    def predict(self, vectors: np.ndarray) -> np.ndarray:
        """预测。"""
        if self.train_vectors.shape[0] == 0:
            return np.zeros(vectors.shape[0], dtype=np.float64)
        kernel = kernel_matrix(vectors, self.train_vectors, self.power)
        return kernel @ self.dual_coefficients

    def weight_hash(self) -> str:
        """模型权重哈希。

        登记册要求「模型权重哈希与配置绑定」。哈希覆盖对偶系数、
        核参数、正则强度与描述符版本 —— 任何一项变了，哈希就变。
        """
        payload = {
            "dual_coefficients": [float(v) for v in self.dual_coefficients],
            "kernel_power": float(self.power),
            "alpha": float(self.alpha),
            "descriptor_version": self.descriptor_version,
            "property": self.property,
            "n_train": int(self.n_train),
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True,
                       ensure_ascii=False).encode("utf-8")).hexdigest()

    def digest_payload(self) -> dict:
        return {
            "dual_coefficients": [float(v) for v in self.dual_coefficients],
            "kernel_power": float(self.power),
            "alpha": float(self.alpha),
            "descriptor_version": self.descriptor_version,
            "property": self.property,
            "n_train": self.n_train,
            "weight_hash": self.weight_hash(),
        }


def kernel_matrix(left: np.ndarray, right: np.ndarray,
                  power: float = KERNEL_POWER) -> np.ndarray:
    """结构相似度核矩阵。"""
    n_left, n_right = left.shape[0], right.shape[0]
    matrix = np.zeros((n_left, n_right), dtype=np.float64)
    for i in range(n_left):
        for j in range(n_right):
            value = structural_similarity(left[i], right[j])
            matrix[i, j] = value ** power
    return matrix


def fit_kernel(vectors: np.ndarray, targets: np.ndarray,
               alpha: float = RIDGE_ALPHA,
               power: float = KERNEL_POWER) -> KernelModel:
    """闭式核岭回归。"""
    gram = kernel_matrix(vectors, vectors, power)
    coefficients = np.linalg.solve(gram + alpha * np.eye(gram.shape[0]),
                                   targets)
    return KernelModel(
        dual_coefficients=coefficients, train_vectors=vectors,
        train_targets=targets, power=power, alpha=alpha,
        descriptor_version=DESCRIPTOR_VERSION, property="",
        n_train=int(vectors.shape[0]))


# ---------- 研究 ----------

@dataclass
class SplitResult:
    """一次划分的���果。"""
    seed: int = 0
    train_index: list[int] = field(default_factory=list)
    test_index: list[int] = field(default_factory=list)
    nearest_similarity: list[float] = field(default_factory=list)
    """测试集中每个分子到训练集的最近邻相似度。"""
    absolute_error: list[float] = field(default_factory=list)
    """测试集中每个分子的绝对误差。"""
    in_domain_error: float = 0.0
    """域内平均绝对误差。"""
    out_domain_error: float = 0.0
    """域外平均绝对误差。"""
    in_domain_count: int = 0
    out_domain_count: int = 0
    mae: float = 0.0
    """全测试集的平均绝对误差。"""
    model_hash: str = ""
    """该划分的模型权重哈希。"""
    folds: list[dict] = field(default_factory=list)
    """各折的明细。"""
    cluster_count: int = 0
    """相似度簇的数量。"""


def cluster_by_similarity(vectors: np.ndarray,
                          threshold: float) -> list[list[int]]:
    """按结构相似度做单链接聚类。

    单链接在描述符空间里等价于「相似度 ≥ 阈值的连通分量」，实现用
    并查集。这个聚类不是为了分类化学，而是为了**分组交叉验证**：
    同一簇的分子彼此高度相似，若被拆到训练集与测试集两边，测试就变
    成「见过同一个邻居」——误差会被系统性低估，适用域的结论也就失真。
    """
    n = vectors.shape[0]
    parent = list(range(n))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for i in range(n):
        for j in range(i + 1, n):
            if structural_similarity(vectors[i], vectors[j]) >= threshold:
                root_i, root_j = find(i), find(j)
                if root_i != root_j:
                    parent[root_i] = root_j
    groups: dict[int, list[int]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [sorted(v) for v in groups.values()]


def assign_folds(clusters: list[list[int]], n_folds: int,
                 seed: int) -> list[list[int]]:
    """把簇分配到折。

    分配用「按簇大小降序 + 贪心装箱到当前最小的折」：簇按样本数降序
    排列后依次放进当前样本量最小的折，让各折的样本量尽量接近。簇的
    先后顺序用种子打乱（否则种子不生效，各次划分的折组成会完全相同，
    多种子就量不出任何随机性）。
    """
    if n_folds < 2:
        raise ValueError("折数至少为 2")
    rng = np.random.default_rng(seed)
    jitter = rng.random(len(clusters))
    ordered = sorted(range(len(clusters)),
                     key=lambda i: (-len(clusters[i]), jitter[i]))
    folds: list[list[int]] = [[] for _ in range(n_folds)]
    sizes = [0] * n_folds
    for cluster_index in ordered:
        target = min(range(n_folds), key=lambda k: (sizes[k], k))
        folds[target].extend(clusters[cluster_index])
        sizes[target] += len(clusters[cluster_index])
    return [sorted(f) for f in folds]


def grouped_folds(sim_vectors: np.ndarray, n_folds: int, seed: int,
                  cluster_threshold: float) -> tuple[list[list[int]],
                                                    list[list[int]]]:
    """分组交叉验证的折划分。返回 (折, 簇)。"""
    clusters = cluster_by_similarity(sim_vectors, cluster_threshold)
    return assign_folds(clusters, n_folds, seed), clusters


def run_split(vectors: np.ndarray, targets: np.ndarray, seed: int,
              tau: float, alpha: float = RIDGE_ALPHA,
              n_folds: int = 5,
              cluster_threshold: float = 0.85) -> SplitResult:
    """一次种子下的完整研究（分组交叉验证）。

    划分按**相似度簇**分组：一个簇的分子要么全在训练集，要么全在
    测试集。这样测试集里的分子对模型来说是真正没见过的近邻结构，
    相似度才有区分度，适用域的边界才真实。
    """
    sim_vectors = np.array([similarity_vector(row) for row in vectors])
    folds, clusters = grouped_folds(vectors, n_folds, seed,
                                    cluster_threshold)
    n_samples = vectors.shape[0]

    train_index: list[int] = []
    test_index: list[int] = []
    nearest: list[float] = []
    errors: list[float] = []
    fold_rows: list[dict] = []

    for fold_index, fold in enumerate(folds):
        held = set(fold)
        train = [i for i in range(n_samples) if i not in held]
        if not train or not fold:
            continue
        model = fit_kernel(vectors[train], targets[train], alpha)
        predictions = model.predict(vectors[fold])
        fold_sims: list[float] = []
        fold_errors: list[float] = []
        for position, sample in enumerate(fold):
            probe = vectors[sample]
            best = 0.0
            for candidate in train:
                value = structural_similarity(probe, vectors[candidate])
                if value > best:
                    best = value
            fold_sims.append(best)
            fold_errors.append(abs(float(predictions[position])
                                   - float(targets[sample])))
        train_index.extend(train)
        test_index.extend(fold)
        nearest.extend(fold_sims)
        errors.extend(fold_errors)
        fold_rows.append({
            "fold": fold_index,
            "n_train": len(train),
            "n_test": len(fold),
            "mae": float(np.mean(fold_errors)) if fold_errors else 0.0,
            "min_similarity": float(min(fold_sims)) if fold_sims else 0.0,
            "max_similarity": float(max(fold_sims)) if fold_sims else 0.0,
            "model_hash": model.weight_hash(),
        })

    in_domain = [e for e, s in zip(errors, nearest) if s >= tau]
    out_domain = [e for e, s in zip(errors, nearest) if s < tau]

    return SplitResult(
        seed=seed, train_index=sorted(train_index),
        test_index=sorted(test_index),
        nearest_similarity=nearest, absolute_error=errors,
        in_domain_error=float(np.mean(in_domain)) if in_domain else 0.0,
        out_domain_error=float(np.mean(out_domain)) if out_domain else 0.0,
        in_domain_count=len(in_domain), out_domain_count=len(out_domain),
        mae=float(np.mean(errors)) if errors else 0.0,
        model_hash=fold_rows[0]["model_hash"] if fold_rows else "",
        folds=fold_rows, cluster_count=len(clusters))


@dataclass
class MultiSeedSummary:
    """多种子汇总结果。"""
    seeds: list[int] = field(default_factory=list)
    splits: list[SplitResult] = field(default_factory=list)
    bin_rows: list[dict] = field(default_factory=list)
    """按合并样本池分箱的统计。"""
    per_seed_bin_rows: list[list[dict]] = field(default_factory=list)
    """每个种子单独的分箱统计。"""
    per_seed_rho: list[float] = field(default_factory=list)
    pooled_rho: float = 0.0
    in_domain_error: float = 0.0
    out_domain_error: float = 0.0
    in_domain_count: int = 0
    out_domain_count: int = 0
    in_domain_error_std: float = 0.0
    out_domain_error_std: float = 0.0
    difference: float = 0.0
    difference_over_std: float = 0.0
    mae: float = 0.0


def run_multi_seed(vectors: np.ndarray, targets: np.ndarray,
                   seeds: list[int], tau: float,
                   edges: list[float],
                   alpha: float = RIDGE_ALPHA,
                   n_folds: int = 5,
                   cluster_threshold: float = 0.85) -> MultiSeedSummary:
    """多种子研究并汇总。

    汇总时把各种子的折外预测**合并成一个大样本池**再分箱：单个
    种子只有一百来个折外样本，分箱后每箱常常只剩三五个点，箱均值
    的噪声足以淹没趋势。合并后样本量翻数倍，趋势才稳定可复核。

    但「可重复」不能只看合并结果 —— 所以同时保留**每个种子单独**
    的分箱与秩相关：判据要求每个种子的方向都一致（都是负相关），
    再要求合并后的秩相关足够强。合并样本池给强度，单种子给稳定性。
    """
    splits: list[SplitResult] = []
    pooled_sims: list[float] = []
    pooled_errors: list[float] = []
    per_seed_rows: list[list[dict]] = []
    per_seed_rho: list[float] = []

    for seed in seeds:
        split = run_split(vectors, targets, seed, tau, alpha, n_folds,
                          cluster_threshold)
        splits.append(split)
        pooled_sims.extend(split.nearest_similarity)
        pooled_errors.extend(split.absolute_error)
        rows = bin_errors(split.nearest_similarity, split.absolute_error,
                          edges)
        per_seed_rows.append(rows)
        usable = bin_trend_rows(rows)
        per_seed_rho.append(spearman_rho(
            [row["mean_similarity"] for row in usable],
            [row["mean_abs_error"] for row in usable]))

    pooled_rows = bin_errors(pooled_sims, pooled_errors, edges)
    pooled_usable = bin_trend_rows(pooled_rows)
    pooled_rho = spearman_rho(
        [row["mean_similarity"] for row in pooled_usable],
        [row["mean_abs_error"] for row in pooled_usable])

    in_domain = [e for e, s in zip(pooled_errors, pooled_sims) if s >= tau]
    out_domain = [e for e, s in zip(pooled_errors, pooled_sims) if s < tau]

    per_seed_in = [sp.in_domain_error for sp in splits if sp.in_domain_count]
    per_seed_out = [sp.out_domain_error for sp in splits if sp.out_domain_count]
    in_std = float(np.std(per_seed_in)) if len(per_seed_in) > 1 else 0.0
    out_std = float(np.std(per_seed_out)) if len(per_seed_out) > 1 else 0.0

    in_error = float(np.mean(in_domain)) if in_domain else 0.0
    out_error = float(np.mean(out_domain)) if out_domain else 0.0
    difference = out_error - in_error
    # 差异相对于**种子间波动**的倍数。种子的标准差是划分随机性带来
    # 的噪声底噪，差异必须显著高于它，才不是划分运气好。
    noise = max(in_std, out_std)
    ratio = difference / noise if noise > 0 else (0.0 if difference <= 0
                                                  else float("inf"))

    return MultiSeedSummary(
        seeds=list(seeds), splits=splits, bin_rows=pooled_rows,
        per_seed_bin_rows=per_seed_rows, per_seed_rho=per_seed_rho,
        pooled_rho=pooled_rho, in_domain_error=in_error,
        out_domain_error=out_error, in_domain_count=len(in_domain),
        out_domain_count=len(out_domain), in_domain_error_std=in_std,
        out_domain_error_std=out_std, difference=difference,
        difference_over_std=ratio,
        mae=float(np.mean(pooled_errors)) if pooled_errors else 0.0)


def bin_errors(similarities: list[float], errors: list[float],
               edges: list[float]) -> list[dict]:
    """按相似度分箱统计误差。

    edges 是分箱边界（升序）。第 k 个箱是 [edges[k], edges[k+1])，
    最后一个箱含右端点。
    """
    if len(edges) < 2:
        raise ValueError("分箱边界至少需要两个")
    if list(edges) != sorted(edges):
        raise ValueError("分箱边界必须单调")
    rows: list[dict] = []
    for k in range(len(edges) - 1):
        low, high = edges[k], edges[k + 1]
        members = [(s, e) for s, e in zip(similarities, errors)
                   if low <= s < high or (k == len(edges) - 2 and s == high)]
        errors_in = [e for _, e in members]
        rows.append({
            "bin_index": k,
            "sim_low": low,
            "sim_high": high,
            "count": len(errors_in),
            "mean_abs_error": float(np.mean(errors_in)) if errors_in else 0.0,
            "median_abs_error": float(np.median(errors_in)) if errors_in else 0.0,
            "max_abs_error": float(np.max(errors_in)) if errors_in else 0.0,
            "mean_similarity": float(np.mean([s for s, _ in members]))
            if members else 0.0,
        })
    return rows


def spearman_rho(x: list[float], y: list[float]) -> float:
    """Spearman 秩相关。

    秩相关对分箱数据的单调趋势是恰当的度量：它只关心次序，不关心
    误差的量纲。
    """
    if len(x) != len(y) or len(x) < 2:
        return 0.0
    rank_x = _ranks(x)
    rank_y = _ranks(y)
    numerator = float(np.sum((rank_x - rank_x.mean()) * (rank_y - rank_y.mean())))
    denominator = math.sqrt(
        float(np.sum((rank_x - rank_x.mean()) ** 2))
        * float(np.sum((rank_y - rank_y.mean()) ** 2)))
    if denominator <= 0:
        return 0.0
    return numerator / denominator


def _ranks(values: list[float]) -> np.ndarray:
    """平均秩（并列取均值）。"""
    arr = np.asarray(values, dtype=np.float64)
    order = np.argsort(arr, kind="mergesort")
    ranks = np.zeros(len(arr), dtype=np.float64)
    index = 0
    while index < len(arr):
        stop = index
        while stop + 1 < len(arr) and arr[order[stop + 1]] == arr[order[index]]:
            stop += 1
        average = (index + stop) / 2.0 + 1.0
        for position in range(index, stop + 1):
            ranks[order[position]] = average
        index = stop + 1
    return ranks


def bin_trend_rows(bin_rows: list[dict]) -> list[dict]:
    """从分箱结果里取可用于趋势判据的箱（样本数足够）。"""
    return [row for row in bin_rows if row["count"] >= MIN_BIN_COUNT]


# ---------- 摘要 ----------

def digest_of(payload) -> str:
    """结果摘要哈希。"""
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True,
                   default=float).encode("utf-8")).hexdigest()
