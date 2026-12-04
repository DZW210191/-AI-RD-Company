# -*- coding: utf-8 -*-
"""澄清问题的近义去重。

**为什么需要这个模块**

需求理解跑真实端点时暴露出来的：澄清问题在**近义改写**层面增殖。同一
主题被反复提问，只是措辞不同：

    「Eb/N0 扫描范围和步长是多少（例如 -2 dB 到 20 dB、步长 1 dB）？」
    「Eb/N0 扫描范围与步长具体是多少（请给出明确的点列表，例如 …）？」

一条指令实测累积 25 个澄清问题，其中「PNG 规格」问了 3 遍、「CSV 需要
包含哪些列」问了 2 遍。CEO 要逐个回答 —— 这与「CEO 只提需求」的目标
直接相悖：待办清单淹没在措辞变体里，真正的缺口反而看不见。

现有的去重只比对 `(dimension, question)` 完全相等，换个措辞就漏掉了。
这里补一层近义判定。

**判定方法**

先把两句话归一化到「主题词」层面，再比字组：

- 归一化：去数字、去标点、转小写、连词归一（以及/和/及 → 与）、并去掉
  疑问与客套填充词（具体、多少、什么、请问、请、要求、是否、如何…）。
  填充词是改写时最容易变、又不携带主题信息的部分 —— 「是什么」改成
  「具体是多少」不该影响判定。
- 二元字组（bigram）的 Jaccard 与包含度（containment）：
  Jaccard = 交集 / 并集（长度相当时用它）；包含度 = 交集 / 较短的集合
  （一个是另一个的扩写时用它）。
- 单词字组（unigram）包含度作为补充：填充词被剥掉后，主题词完全一致的
  两句话（「仿真实现语言与依赖」/「仿真实现使用何种语言与依赖」）在
  bigram 上只有 0.54，但 unigram 包含度是 1.0。取「unigram 包含度 ≥ 0.99
  且 bigram 包含度 ≥ 0.5」作为近义。

**为什么不用纯 unigram**：unigram 分不清「误码率**下**限要测到多少」与
「误码率**上**限要测到多少」—— 只差一个字，包含度 0.875 却完全是两个
问题。bigram 保留了这个区分（0.556）。所以两个指标都要。

**否定词校验**：字组比对对否定不敏感 —— 「图表是否需要误差棒」与「图表
不需要误差棒」的包含度是 1.0，但它们是相反的要求。但只看「否定词集合
是否不同」就一律否决也不对：「……标记为豁免**不**参与 15% 相对容差判定」
里的「不」否的是从句，与「……应如何判定（标记豁免、还是改用某个绝对偏差
口径）」仍然是同一个问题。正确的判据是**被否定的谓语是否在另一句里以
肯定形式出现**：「不需要误差棒」否定的「需要」在「是否需要误差棒」里
就是肯定出现的 —— 这才是真的相反要求。

**「无」不算否定**：「无编码」「无 FEC」「无线」是领域术语。「无需」「无须」
单独作为词条匹配。

**阈值取 0.75 而不是更高**：宁可漏掉一对近义问题，也不要把两个不同的
问题误判成同一个 —— 漏掉的代价是多问一句，误判的代价是 CEO 白答一遍
却什么也没解决。

**只去重、不改写**：判定为近义时保留先落表的那条，后来的直接丢弃。
已经答复的问题同样参与比对 —— 答复过的话题换个措辞再问一遍，CEO 的
答复仍然适用。

**这个模块不是主力**。真实数据上，澄清增殖的**根因**是提示词里只给了
模型「已答复的问题」，没给「已提出但尚未答复的问题」—— 模型看不到 CEO
手上已有的待办，只能凭记忆重问，换个措辞就变成一条新的待办。修好提示词
（`intake.py:build_prompt` 的 pending 参数）之后，模型自己就不重问了。

这个模块是**兜底**：模型偶尔还是会换个说法重提一遍，那时把它挡掉。
词法相似度有天花板 —— 「Eb/N0 扫描范围和步长是多少」与「Eb/N0 扫描
范围与步长具体是多少」判得出，「5 次重复采样是每次独立运行单独出数还
是合并成一次判定」与「5 次重复采样是每个点都做 5 次完整仿真」判不出
（字面差太远，但问的是同一件事）。这种只能靠提示词解决，词法判不了。

**试过但放弃的方案**：主题干（第一个疑问词之前的片段）包含度。它能抓到
更多近义对，但在真实的 63 条历史澄清上多判出 88 对 —— 大量假阳性，
比如「Eb/N0 扫描范围和步长是多少」与「Eb/N0 上限是否需要覆盖到深水区」
被判成同一个问题（问的是范围步长 vs 要不要覆盖深水区，是两件事）。
代价（CEO 白答一遍却什么也没解决）大于收益（少问一句），所以不用。
"""
from __future__ import annotations

import re
from typing import Callable, TypeVar

T = TypeVar("T")

#: 近义判定阈值（包含度）。见模块文档的实测依据。
NEAR_DUPLICATE_THRESHOLD = 0.75

#: 归一化时剥掉的字符：数字、标点、空白。数字与单位在改写里最容易变
#: （「步长 1 dB」与「步长 0.5 dB」），剥掉后剩下的才是主题词。
_STRIP = re.compile(r"[^0-9a-z一-鿿]+")
_DIGITS = re.compile(r"[0-9]+")

#: 疑问词与客套话。改写时最容易变、又不携带主题信息的部分。
#: 注意「需要」不在此列 —— 「需要哪些列」与「需要误差棒」里的「需要」
#: 是谓语，去掉会让两个不同的句子撞成同一个。
_FILLER = re.compile(
    "具体|多少|什么|哪种|哪些|请问|请|要求|是否|能否|可以|应该|"
    "给出|提供|列出|说明|解释|确定|定义|清楚|明确|一下|分别|还有|另外|"
    "如何|怎样|怎么|呢|吗|吧|啊|如下|情况|问题|我们|希望|想要|打算|时"
)

#: 连词归一：「以及」「和」「及」与「与」同义，但字形不同会拉低包含度。
_CONJ = re.compile("以及|和|及")
_CONJ_CANON = "与"

#: 否定词。字组比对对否定不敏感，靠这一组兜住。
#: 不含「无」—— 「无编码」「无 FEC」「无线」是领域术语不是否定；
#: 「无需」单独作为一个词条匹配。
_NEGATION = frozenset("不没非勿莫禁")
_NEGATION_WORD = re.compile("无需|无须")

_UNI = re.compile(r"[一-鿿]|[a-z]+")


def _normalize(text: str) -> str:
    """归一化问题文本：去填充词、去数字、去标点、转小写。"""
    s = (text or "").lower()
    s = _CONJ.sub(_CONJ_CANON, s)
    s = _FILLER.sub("", s)
    s = _DIGITS.sub(" ", s)
    return _STRIP.sub(" ", s).strip()


def _bigrams(text: str) -> set[str]:
    """二元字组集合。中文按字切，英文按字串切。

    单字文本退化为自身单元素集合 —— 一个字的问句虽然没有字组可比，
    但仍能作为「已覆盖」的证据。
    """
    if not text:
        return set()
    if len(text) < 2:
        return {text}
    return {text[i:i + 2] for i in range(len(text) - 1)}


def _unigrams(text: str) -> set[str]:
    """单字（中文）与单词（英文）集合。"""
    return set(_UNI.findall(text))


def _negations(text: str) -> set[str]:
    """归一化文本里出现的否定词。"""
    found = {ch for ch in _normalize(text) if ch in _NEGATION}
    if _NEGATION_WORD.search(text or ""):
        found.add("无")
    return found


def _neg_units(text: str) -> set[str]:
    """被否定的谓语单元：否定词 + 其后两个字。

    只知道「有否定」不够 —— 「是否需要误差棒」与「不需要误差棒」是
    相反的要求，而「理论误码率低于容差下限的点如何判定」与
    「……是标记为豁免不参与 15% 相对容差判定」里那个「不」否定的
    是个从句，两句话仍然是同一个问题。
    区分办法：看被否定的谓语在另一句里是否以肯定形式出现 ——
    「不需要误差棒」否定的「需要」在另一句里就是「需要」，
    说明两句话问的同一件事、要求相反。
    """
    s = _normalize(text)
    units: set[str] = set()
    for i, ch in enumerate(s):
        if ch in _NEGATION:
            units.add(s[i:i + 3])
    for m in _NEGATION_WORD.finditer(text or ""):
        units.add(_normalize(m.group() + text[m.end():m.end() + 2]))
    return units


def _negation_opposed(neg_text: str, plain_text: str) -> bool:
    """neg_text 里的否定，是否否定了 plain_text 里的同一个谓语。

    判据：把否定词从 neg_text 里拿掉之后，两句话就变成同一件事了 ——
    「不需要误差棒」去掉「不」是「需要误差棒」，另一句「图表是否需要
    误差棒」问的正是这个。所以两句是同一个问题、要求相反。
    """
    bare = _strip_negation(neg_text)
    if not bare:
        return False
    j, c = similarity(bare, plain_text)
    return j >= NEAR_DUPLICATE_THRESHOLD or c >= NEAR_DUPLICATE_THRESHOLD


def _strip_negation(text: str) -> str:
    """把否定词去掉，剩下的就是「除了否定之外还有什么」。"""
    s = _NEGATION_WORD.sub("", text or "")
    return "".join(ch for ch in s if ch not in _NEGATION)


def similarity(a: str, b: str) -> tuple[float, float]:
    """两个问题的字组相似度。返回 (jaccard, containment)。"""
    ga, gb = _bigrams(_normalize(a)), _bigrams(_normalize(b))
    if not ga or not gb:
        return 0.0, 0.0
    inter = len(ga & gb)
    if not inter:
        return 0.0, 0.0
    jaccard = inter / len(ga | gb)
    containment = inter / min(len(ga), len(gb))
    return jaccard, containment


def _topic_containment(a: str, b: str) -> float:
    """主题词（单字/单词）包含度。"""
    ua, ub = _unigrams(_normalize(a)), _unigrams(_normalize(b))
    if not ua or not ub:
        return 0.0
    return len(ua & ub) / min(len(ua), len(ub))


def is_near_duplicate(a: str, b: str,
                      threshold: float = NEAR_DUPLICATE_THRESHOLD) -> bool:
    """两个问题是否说的是同一件事。

    判定条件（任一成立）：

    - bigram 包含度 ≥ 阈值；
    - bigram Jaccard ≥ 阈值（长度相当时与包含度同量级，作为兜底）；
    - 主题词包含度 ≥ 0.99 且 bigram 包含度 ≥ 0.5（填充词剥落后主题
      词完全一致，但字组被「何种」「使用」这类替换词切碎）。

    否定词集合不一致、且被否定的谓语在另一句里以肯定形式出现时判为
    不同 —— 也就是说两句话问的是同一件事、要求相反
    （「需要误差棒」/「不需要误差棒」）。
    否定的对象不同时（题目本身不同），无论包含度多高都是两个问题。
    """
    jaccard, containment = similarity(a, b)
    near = containment >= threshold or jaccard >= threshold
    if not near and _topic_containment(a, b) >= 0.99 and containment >= 0.5:
        near = True
    if not near:
        return False
    if _negations(a) != _negations(b):
        # 否定不一致。把两边的否定都拿掉再比一次 —— 如果拿掉之后两句
        # 就是同一件事（「不需要误差棒」/「是否需要误差棒」），那是
        # 同一个问题、要求相反。
        bare_a, bare_b = _strip_negation(a), _strip_negation(b)
        j, c = similarity(bare_a, bare_b)
        if j >= threshold or c >= threshold:
            return False
    return True


def filter_near_duplicates(items: list[T],
                            existing: list[str] | None = None,
                            threshold: float = NEAR_DUPLICATE_THRESHOLD,
                            key: Callable[[T], str] | None = None,
                            ) -> list[T]:
    """滤掉与既有清单或彼此近义的问题。

    existing 是已经落表的问题（不论是否已答复）；items 是本轮模型
    新提出的问题。返回保留下来的问题，按原顺序。

    key 用于从元素里取参与比对的文本 —— 元素本身不是字符串时用它
    （例如元素是 (维度, 问题, 是否阻塞) 三元组）。
    """
    text_of = key if key is not None else (lambda x: x)  # type: ignore[arg-type,assignment]
    seen = list(existing or [])
    kept: list[T] = []
    for item in items:
        text = text_of(item)
        if any(is_near_duplicate(text, other, threshold) for other in seen):
            continue
        kept.append(item)
        seen.append(text)
    return kept


__all__ = ["NEAR_DUPLICATE_THRESHOLD", "filter_near_duplicates",
           "is_near_duplicate", "similarity"]
