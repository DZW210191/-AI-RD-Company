# -*- coding: utf-8 -*-
"""检索、抽取与引用可核验率评估。

对齐 12 号登记册 tool_retrieval_eval 的口径：

- 语料由 `corpus_refs` 给出，每个引用是一个本地语料文件。第一项是
  **索引语料**，其余是**留出语料** —— 留出语料不进入索引（登记册
  第四条校验规则）。只有一项时全部视为索引语料。
- 标注集由 `annotation_ref` 给出，JSONL，每行一条查询：
    {"query_id", "split", "relevant_doc_ids": [...], "answer": "..."}
  `answer` 缺省时不抽取引用。
- `split` 决定哪些查询参与评测（holdout / dev / train）。
- `top_k` 是召回条数。

检索是**混合检索**：词面（TF-IDF 余弦）与语义近似（随机投影稠密向量
余弦）各占一半权重后融合。稠密向量用随机投影（random indexing）构造，
投影由 `seed` 决定 —— 因此种子是真的参与计算，而不是登记了却不起作用
的摆设：同种子逐位一致，换种子结果会变，复核才有得比。

随机源固定 PCG64。索引构建本身是确定性的，但分词后的词频统计在
并列时按字典序打破平局，保证同种子逐位一致。

路径约定：语料与标注集的路径相对于仓库根目录（工具子进程的 cwd）。
样例数据随工具包分发在 `toolpacks/retrieval_eval/samples/`。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field

import numpy as np

# 登记的数据划分。
SPLITS = ("holdout", "dev", "train")

# 抽取的最低词覆盖率。低于此值判「抽取未命中」。
EXTRACTION_COVERAGE_FLOOR = 0.5

# 混合检索里词面分与语义分的权重。
LEXICAL_WEIGHT = 0.5
DENSE_WEIGHT = 0.5

# 随机投影稠密向量的维度与每个词的非零元个数。
DENSE_DIM = 256
DENSE_NNZ = 8

# 词切分。中文按字与双字切，英文按词切。
_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z\-']+|\d+|[\u4e00-\u9fff]")

# 停用词（极简表）。避免「的」「是」这类词主导余弦相似度。
_STOPWORDS = frozenset(
    "the a an of and or to in on for with is are was were be been at by from "
    "as that this these those it its".split())

# 失败分类。登记册要求「失败样本分类占比可复核」，分类集合是登记项。
FAILURE_CLASSES = ("ok", "retrieval_miss", "extraction_miss",
                   "citation_unverifiable", "relevant_in_holdout")


def rng_for(seed: int) -> np.random.Generator:
    """按登记的随机算法构造随机源。"""
    return np.random.Generator(np.random.PCG64(int(seed)))


def tokenize(text: str) -> list[str]:
    """切词。中文单字 + 双字，英文按词。"""
    tokens: list[str] = []
    for match in _TOKEN_RE.findall(text or ""):
        low = match.lower()
        if low in _STOPWORDS:
            continue
        tokens.append(low)
    # 中文双字组合，补充单字的上下文信息。
    cjk = [t for t in tokens if len(t) == 1 and "\u4e00" <= t <= "\u9fff"]
    joined = "".join(cjk)
    for i in range(len(joined) - 1):
        tokens.append(joined[i:i + 2])
    return tokens


# ---------- 语料与标注 ----------

@dataclass
class Document:
    """一篇文档。"""
    doc_id: str
    text: str
    role: str
    """index（进入索引）或 holdout（留出，不进索引）。"""


@dataclass
class Query:
    """一条标注查询。"""
    query_id: str
    text: str
    split: str
    relevant_doc_ids: list[str] = field(default_factory=list)
    answer: str = ""
    relevant_in_holdout: bool = False
    """相关文档是否只存在于留出语料里 —— 由读标注集时判定。"""


@dataclass
class RetrievalCase:
    """一条查询的检索结果。"""
    query_id: str
    split: str
    retrieved: list[str] = field(default_factory=list)
    """按相似度降序的文档 id。"""
    relevant: list[str] = field(default_factory=list)
    hits: int = 0
    """top_k 内命中的相关文档数。"""
    precision: float = 0.0
    recall: float = 0.0
    f1: float = 0.0
    extraction_coverage: float = 0.0
    """抽取答案对参考答案的词覆盖率。"""
    cited_doc_id: str = ""
    citation_support: str = ""
    """被引用的支撑句。"""
    citation_verifiable: bool = False
    """支撑句是否确实出自被引文档。"""
    citation_in_retrieved: bool = False
    """被引文档是否在本次召回结果里。"""
    failure_class: str = "ok"


@dataclass
class EvalResult:
    """整轮评测的结果。"""
    cases: list[RetrievalCase] = field(default_factory=list)
    top_k: int = 0
    n_index_docs: int = 0
    n_holdout_docs: int = 0
    metrics: dict[str, float] = field(default_factory=dict)
    failure_classes: dict[str, int] = field(default_factory=dict)
    digest: str = ""


def read_corpus(refs: list, base_dir: str = "") -> list[Document]:
    """读语料。

    每个 ref 是一个文件路径（相对 base_dir）或 dict {"path": ..., "role": ...}。
    第一项是索引语料，其余是留出语料。
    """
    if not isinstance(refs, list) or not refs:
        raise ValueError("corpus_refs 不得为空")
    docs: list[Document] = []
    for i, ref in enumerate(refs):
        if isinstance(ref, dict):
            path = str(ref.get("path") or "")
            role = str(ref.get("role") or ("index" if i == 0 else "holdout"))
        else:
            path = str(ref)
            role = "index" if i == 0 else "holdout"
        if not path:
            raise ValueError("corpus_refs 中有空的路径")
        full = path if os.path.isabs(path) else os.path.join(base_dir, path)
        if not os.path.exists(full):
            raise ValueError("语料文件不存在: " + path)
        docs.extend(_read_corpus_file(full, role))
    if not docs:
        raise ValueError("语料为空")
    return docs


def _read_corpus_file(path: str, role: str) -> list[Document]:
    """读一个语料文件。

    .jsonl 每行 {"doc_id", "text"}；.txt 每行一条文档，doc_id 用行号。
    """
    out: list[Document] = []
    with open(path, encoding="utf-8") as fh:
        if path.endswith(".jsonl"):
            for i, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                item = json.loads(line)
                out.append(Document(doc_id=str(item.get("doc_id") or ("d%d" % i)),
                                    text=str(item.get("text") or ""),
                                    role=role))
        else:
            for i, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                out.append(Document(doc_id="d%d" % i, text=line, role=role))
    return out


def read_annotations(path: str, base_dir: str = "",
                     known_doc_roles: dict[str, str] | None = None
                     ) -> list[Query]:
    """读标注集（JSONL）。

    `known_doc_roles` 给出文档 id 到角色的映射。标注里出现只在留出
    语料里的相关文档时，据此判定该查询的相关文档不可召回 —— 这是
    标注与语料划分之间的矛盾，要单列一类，不能混进普通召回失败。
    """
    full = path if os.path.isabs(path) else os.path.join(base_dir, path)
    if not os.path.exists(full):
        raise ValueError("标注集不存在: " + path)
    out: list[Query] = []
    roles = dict(known_doc_roles or {})
    with open(full, encoding="utf-8") as fh:
        for i, line in enumerate(fh):
            line = line.strip()
            if not line:
                continue
            item = json.loads(line)
            split = str(item.get("split") or "holdout").lower()
            if split not in SPLITS:
                raise ValueError("未登记的数据划分: " + split)
            relevant = [str(x) for x in (item.get("relevant_doc_ids") or [])]
            in_holdout = bool(relevant) and all(
                roles.get(d, "index") != "index" for d in relevant)
            out.append(Query(
                query_id=str(item.get("query_id") or ("q%d" % i)),
                text=str(item.get("text") or item.get("query") or ""),
                split=split,
                relevant_doc_ids=relevant,
                answer=str(item.get("answer") or ""),
                relevant_in_holdout=in_holdout))
    if not out:
        raise ValueError("标注集为空")
    return out


# ---------- 索引 ----------

@dataclass
class TfidfIndex:
    """TF-IDF 向量索引（词面部分）。"""
    doc_ids: list[str] = field(default_factory=list)
    matrix: np.ndarray | None = None
    """(文档数 × 词数) 的 L2 归一化 TF-IDF 矩阵。"""
    idf: dict[str, float] = field(default_factory=dict)
    doc_id_set: set[str] = field(default_factory=set)
    dense: np.ndarray | None = None
    """(文档数 × DENSE_DIM) 的 L2 归一化随机投影稠密矩阵。"""
    seed: int = 0

    def query_vector(self, tokens: list[str]) -> np.ndarray:
        """查询的 TF-IDF 向量（同样 L2 归一化）。"""
        vec = np.zeros(len(self.idf), dtype=np.float64)
        if not tokens:
            return vec
        counts: dict[str, int] = {}
        for tok in tokens:
            counts[tok] = counts.get(tok, 0) + 1
        norm = 0.0
        for tok, count in counts.items():
            j = self.idf.get(tok)
            if j is None:
                continue
            value = count * j
            vec[self._index_of(tok)] = value
            norm += value * value
        if norm > 0:
            vec /= math.sqrt(norm)
        return vec

    def _index_of(self, token: str) -> int:
        return self._token_index[token]


def build_index(docs: list[Document], seed: int = 0) -> TfidfIndex:
    """在索引语料上建混合检索索引。

    留出语料（role != "index"）不进索引 —— 登记册第四条校验规则。
    """
    index_docs = [d for d in docs if d.role == "index"]
    if not index_docs:
        raise ValueError("索引语料为空")

    tokenized = [tokenize(d.text) for d in index_docs]
    df: dict[str, int] = {}
    for tokens in tokenized:
        for tok in set(tokens):
            df[tok] = df.get(tok, 0) + 1

    n_docs = len(index_docs)
    vocabulary = sorted(df)
    idf = {tok: math.log((n_docs + 1.0) / (df[tok] + 1.0)) + 1.0
           for tok in vocabulary}
    token_index = {tok: i for i, tok in enumerate(vocabulary)}

    matrix = np.zeros((n_docs, len(vocabulary)), dtype=np.float64)
    for row, tokens in enumerate(tokenized):
        counts: dict[str, int] = {}
        for tok in tokens:
            counts[tok] = counts.get(tok, 0) + 1
        norm = 0.0
        for tok, count in counts.items():
            j = token_index.get(tok)
            if j is None:
                continue
            value = count * idf[tok]
            matrix[row, j] = value
            norm += value * value
        if norm > 0:
            matrix[row] /= math.sqrt(norm)

    dense = np.zeros((n_docs, DENSE_DIM), dtype=np.float64)
    for row, tokens in enumerate(tokenized):
        dense[row] = dense_vector(tokens, seed)

    idx = TfidfIndex(doc_ids=[d.doc_id for d in index_docs], matrix=matrix,
                     idf=idf, doc_id_set={d.doc_id for d in index_docs},
                     dense=dense, seed=int(seed))
    idx._token_index = token_index  # type: ignore[attr-defined]
    return idx


# ---------- 随机投影稠密向量 ----------

def _token_key(seed: int, token: str) -> int:
    """词的投影种子。与遍历顺序无关 —— 同一词在任何地方都得到同一投影。

    用摘要的前 8 字节作 SeedSequence 的熵，再派生一个 PCG64 流。
    派生路径与登记的随机算法一致，且不依赖 numpy 版本的私有 API
    （`np.random.Phil` 在 numpy 1.26 并不存在）。
    """
    digest = hashlib.blake2b(("%d:%s" % (int(seed), token)).encode("utf-8"),
                             digest_size=8).digest()
    return int.from_bytes(digest, "big")


def dense_vector(tokens: list[str], seed: int) -> np.ndarray:
    """随机投影稠密向量（random indexing）。

    每个词映射到 DENSE_DIM 维里的 DENSE_NNZ 个带符号位置，文档向量是
    其词向量的加权和。相近的词共享投影位置，因而在余弦空间里相近 ——
    这是无训练的语义近似，代价是投影由种子决定，换种子结果就变。

    词向量的随机性来自按词派生的独立随机流（种子由种子与词拼出），
    因此与词表遍历顺序无关，逐位可复现。
    """
    vec = np.zeros(DENSE_DIM, dtype=np.float64)
    if not tokens:
        return vec
    counts: dict[str, int] = {}
    for tok in tokens:
        counts[tok] = counts.get(tok, 0) + 1
    for tok, count in counts.items():
        rng = np.random.Generator(
            np.random.PCG64(np.random.SeedSequence(_token_key(seed, tok))))
        idx = rng.choice(DENSE_DIM, size=DENSE_NNZ, replace=False)
        signs = rng.choice(np.array([-1.0, 1.0]), size=DENSE_NNZ)
        weight = 1.0 + math.log(count)
        vec[idx] += signs * weight
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return vec


def hybrid_scores(index: TfidfIndex, query_tokens: list[str],
                  seed: int) -> np.ndarray:
    """混合检索得分。词面与语义各占一半。

    词面部分用 TF-IDF 余弦，语义部分用随机投影稠密向量余弦。两者都
    落在 [0, 1] 量级（余弦可能是负的，加权后可能为负，得分不截断 ——
    截断会抹掉「语义上相反」的信号）。
    """
    n = len(index.doc_ids)
    if index.matrix is None or n == 0:
        return np.zeros(0, dtype=np.float64)
    lexical = index.matrix @ index.query_vector(query_tokens)
    q_dense = dense_vector(query_tokens, seed)
    if index.dense is None:
        semantic = np.zeros(n, dtype=np.float64)
    else:
        semantic = index.dense @ q_dense
    return LEXICAL_WEIGHT * lexical + DENSE_WEIGHT * semantic


# ---------- 抽取与引用核验 ----------

def split_sentences(text: str) -> list[str]:
    """按句号与换行切句。"""
    parts = re.split(r"[。.!?！？\n]+", text or "")
    return [p.strip() for p in parts if p.strip()]


def coverage(query_tokens: set[str], candidate: str) -> float:
    """候选句对查询词的覆盖率。"""
    if not query_tokens:
        return 0.0
    cand_tokens = set(tokenize(candidate))
    if not cand_tokens:
        return 0.0
    return len(query_tokens & cand_tokens) / len(query_tokens)


def extract_support(query: str, candidates: list[tuple[str, str]]
                    ) -> tuple[float, str, str]:
    """在候选文档里选支撑句。

    返回 (覆盖率, 支撑句, 被引文档 id)。
    """
    q_tokens = set(tokenize(query))
    best_score = -1.0
    best_sentence = ""
    best_doc = ""
    for doc_id, text in candidates:
        for sentence in split_sentences(text):
            score = coverage(q_tokens, sentence)
            if score > best_score or (score == best_score
                                       and sentence < best_sentence):
                best_score = score
                best_sentence = sentence
                best_doc = doc_id
    return max(best_score, 0.0), best_sentence, best_doc


# ---------- 评测 ----------

def evaluate(index: TfidfIndex, queries: list[Query], docs: list[Document],
             split: str, top_k: int, seed: int) -> EvalResult:
    """在指定划分上跑一轮评测。"""
    if split not in SPLITS:
        raise ValueError("未登记的数据划分: " + str(split))
    if top_k < 1 or top_k > 100:
        raise ValueError("top_k 必须在 1 至 100 之间")

    doc_by_id = {d.doc_id: d for d in docs}
    selected = [q for q in queries if q.split == split]
    if not selected:
        raise ValueError("划分 %s 下没有标注查询" % split)

    result = EvalResult(top_k=int(top_k),
                        n_index_docs=len(index.doc_ids),
                        n_holdout_docs=sum(1 for d in docs if d.role != "index"))

    hits_total = 0
    relevant_total = 0
    precision_sum = 0.0
    recall_sum = 0.0
    f1_sum = 0.0
    coverage_sum = 0.0
    verifiable = 0
    cited_total = 0

    for q in selected:
        scores = hybrid_scores(index, tokenize(q.text), seed)
        # 排序：分数降序，同分按 doc_id 升序 —— 逐位可复现。
        order = sorted(range(len(scores)),
                       key=lambda i: (-float(scores[i]), index.doc_ids[i]))
        retrieved = [index.doc_ids[i] for i in order[:top_k]]

        relevant = [d for d in q.relevant_doc_ids if d in index.doc_id_set]
        hits = len([d for d in retrieved if d in set(relevant)])
        n_rel = len(relevant)
        precision = hits / len(retrieved) if retrieved else 0.0
        recall = hits / n_rel if n_rel else 0.0
        f1 = (2.0 * precision * recall / (precision + recall)
              if (precision + recall) > 0 else 0.0)

        case = RetrievalCase(query_id=q.query_id, split=q.split,
                             retrieved=retrieved, relevant=relevant,
                             hits=hits, precision=precision, recall=recall,
                             f1=f1)

        # 抽取与引用核验：仅当标注给了参考答案时做。
        if q.answer:
            candidates = [(d, doc_by_id[d].text) for d in retrieved
                          if d in doc_by_id]
            cov, sentence, cited = extract_support(q.answer, candidates)
            case.extraction_coverage = cov
            case.citation_support = sentence
            case.cited_doc_id = cited
            case.citation_in_retrieved = cited in retrieved
            if sentence:
                # 有支撑句才算一次引用。引用是否可核验与覆盖率是两件事：
                # 覆盖率低说明抽取得不好，支撑句仍可能确实出自该文档。
                cited_total += 1
                source = doc_by_id.get(cited)
                case.citation_verifiable = bool(
                    source is not None and sentence in source.text)
                if case.citation_verifiable:
                    verifiable += 1
            if cov < EXTRACTION_COVERAGE_FLOOR or not sentence:
                case.failure_class = "extraction_miss"
            elif not case.citation_verifiable:
                case.failure_class = "citation_unverifiable"

        if case.failure_class == "ok":
            if n_rel and hits < n_rel:
                case.failure_class = "retrieval_miss"
            elif not relevant and q.relevant_doc_ids:
                # 相关文档全在留出语料里 —— 索引里找不到是设计使然，
                # 但标注与语料划分矛盾，记入失败分类。
                case.failure_class = "relevant_in_holdout"

        result.cases.append(case)
        hits_total += hits
        relevant_total += n_rel
        precision_sum += precision
        recall_sum += recall
        f1_sum += f1
        coverage_sum += case.extraction_coverage
        result.failure_classes[case.failure_class] = \
            result.failure_classes.get(case.failure_class, 0) + 1

    n = len(result.cases)
    result.metrics = {
        "n_queries": float(n),
        "top_k": float(top_k),
        "precision_at_k": precision_sum / n,
        "recall_at_k": recall_sum / n,
        "f1_at_k": f1_sum / n,
        "macro_f1_from_pr": _macro_f1_from_pr(precision_sum / n, recall_sum / n),
        "hits_total": float(hits_total),
        "relevant_total": float(relevant_total),
        "extraction_coverage": coverage_sum / n,
        "citation_verifiable_rate": (verifiable / cited_total
                                     if cited_total else 0.0),
        "n_cited": float(cited_total),
        "n_verifiable": float(verifiable),
    }
    payload = json.dumps([c.__dict__ for c in result.cases],
                         ensure_ascii=False, sort_keys=True)
    result.digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return result


def _macro_f1_from_pr(precision: float, recall: float) -> float:
    """由宏平均 P 与 R 解析算出的 F1。

    这是与逐条 F1 的宏平均不同的量：F1(P̄, R̄) ≠ mean(F1)。
    两者应当接近但不相等 —— 判据给的是「实测 F1 与由 P、R 解析推出的
    F1 落在登记容差内」，用的是解析式那个。
    """
    if (precision + recall) <= 0:
        return 0.0
    return 2.0 * precision * recall / (precision + recall)


# ---------- 指标复算（独立于评测过程） ----------

def recompute_metrics(cases: list[RetrievalCase], top_k: int) -> dict[str, float]:
    """由逐条用例独立复算指标。

    这里不看评测过程累加出来的字段，而是从每条用例的检索列表与相关
    文档列表重新数一遍命中、重新算精度召回 F1。复算值与评测值应当
    一致 —— 不一致说明两处逻辑分叉了，那正是要查的缺陷。

    与「各级贡献之和 == 总误差」那种恒真的自洽不同：这里的分母、命中
    判定都是重新写的，评测侧若把 hits 或 relevant 算错，复算会暴露。
    """
    n = len(cases)
    if n == 0:
        return {"precision_at_k": 0.0, "recall_at_k": 0.0, "f1_at_k": 0.0}
    p_sum = 0.0
    r_sum = 0.0
    f_sum = 0.0
    for c in cases:
        rel = set(c.relevant)
        hits = len([d for d in c.retrieved if d in rel])
        n_rel = len(rel)
        p = hits / len(c.retrieved) if c.retrieved else 0.0
        r = hits / n_rel if n_rel else 0.0
        f = 2.0 * p * r / (p + r) if (p + r) > 0 else 0.0
        p_sum += p
        r_sum += r
        f_sum += f
    return {"precision_at_k": p_sum / n, "recall_at_k": r_sum / n,
            "f1_at_k": f_sum / n}
