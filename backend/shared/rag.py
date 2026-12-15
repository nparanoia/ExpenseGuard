"""Hybrid RAG 检索引擎（BM25 稀疏检索 + 语义向量检索 + RRF 倒数排名融合）。

零外部重型依赖（纯标准库 + 可选 OpenAI-compatible Embeddings API 失败降级），
严格保持 backend/shared 架构边界独立。
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

logger = logging.getLogger("expenseguard.rag")

_ZH_STOPWORDS = frozenset(
    {
        "什么",
        "如何",
        "怎么",
        "可以",
        "是否",
        "多少",
        "请问",
        "一下",
        "哪些",
        "怎么算",
        "能不能",
        "关于",
        "的",
        "了",
        "吗",
        "呢",
        "吧",
        "啊",
        "和",
        "与",
        "或",
        "在",
        "是",
        "有",
        "这",
        "那",
        "一个",
        "一笔",
        "怎么报",
        "报销",
    }
)

# 13 组财务/报销领域核心概念同义词族，提升口语化问法与制度/判例术语之间的语义对齐
DOMAIN_CONCEPT_GROUPS: dict[str, tuple[str, ...]] = {
    "__concept_entertainment__": (
        "招待",
        "宴请",
        "请客",
        "客户招待",
        "请客户",
        "喝咖啡",
        "喝茶",
        "商务餐",
        "送礼",
        "伴手礼",
    ),
    "__concept_lodging__": (
        "住宿",
        "酒店",
        "宾馆",
        "房费",
        "每晚",
        "标间",
        "大床房",
        "民宿",
        "住酒店",
    ),
    "__concept_meals__": (
        "餐饮",
        "餐费",
        "工作餐",
        "加班餐",
        "吃饭",
        "食堂",
        "早餐",
        "午餐",
        "晚餐",
        "人均",
    ),
    "__concept_local_transport__": (
        "交通",
        "打车",
        "出租车",
        "网约车",
        "滴滴",
        "高德",
        "地铁",
        "公交",
        "市内交通",
        "通勤",
    ),
    "__concept_intercity_travel__": (
        "差旅大交通",
        "高铁",
        "火车",
        "铁路",
        "12306",
        "机票",
        "航班",
        "飞机",
        "汽车票",
        "退票",
        "改签",
        "退票费",
        "手续费",
        "大交通",
    ),
    "__concept_no_invoice__": (
        "无票",
        "无票特批",
        "丢票",
        "弄丢",
        "丢失",
        "没发票",
        "没有发票",
        "遗失",
        "缺票",
        "年度上限",
        "单次上限",
        "无票额度",
    ),
    "__concept_split_claim__": (
        "拆单",
        "拆分",
        "分开开票",
        "分开报",
        "分拆",
        "化整为零",
        "连号",
    ),
    "__concept_threshold_hugging__": (
        "贴线",
        "踩线",
        "顶格",
        "卡着",
        "贴着标准",
        "压线",
        "上限",
    ),
    "__concept_invoice_integrity__": (
        "重复",
        "查重",
        "红字",
        "红冲",
        "作废",
        "假票",
        "验真",
        "查验",
        "数电",
        "ofd",
        "xml",
    ),
    "__concept_approval_sod__": (
        "审批",
        "职责分离",
        "自审",
        "部门经理",
        "财务",
        "两级审批",
        "付款",
        "导出",
    ),
    "__concept_personal_ledger__": (
        "个人账本",
        "私人消费",
        "生活开支",
        "隔离",
        "主动提交",
        "绑定码",
    ),
    "__concept_spacetime__": (
        "跨城",
        "异地",
        "出差",
        "考勤",
        "打卡",
        "差旅单",
        "日历",
        "行程",
        "时空矛盾",
        "消歧",
    ),
    "__concept_office_fraud__": (
        "办公",
        "假事由",
        "烟酒",
        "白酒",
        "茅台",
        "奶粉",
        "足浴",
        "spa",
        "礼品卡",
        "储值卡",
        "私人消费",
    ),
}


@dataclass(frozen=True)
class DocumentChunk:
    id: str
    title: str
    content: str
    source: str = ""
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class RetrievedChunk:
    id: str
    title: str
    content: str
    source: str
    metadata: dict[str, object]
    bm25_score: float
    dense_score: float
    rrf_score: float


def extract_domain_concepts(text: str) -> list[str]:
    lowered = (text or "").lower()
    concepts: list[str] = []
    for concept, triggers in DOMAIN_CONCEPT_GROUPS.items():
        if any(trigger in lowered for trigger in triggers):
            concepts.append(concept)
    return concepts


def tokenize_zh_en(text: str) -> list[str]:
    """中英混合分词：保留英文/数字词、中文 2-gram 与单字、并注入领域同义词概念 Token。"""
    cleaned = (text or "").strip().lower()
    if not cleaned:
        return []
    tokens: list[str] = []
    for seg in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9_.-]+", cleaned):
        if seg in _ZH_STOPWORDS:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]+", seg):
            if len(seg) == 1:
                tokens.append(seg)
            else:
                for i in range(len(seg) - 1):
                    bg = seg[i : i + 2]
                    if bg not in _ZH_STOPWORDS:
                        tokens.append(bg)
        else:
            tokens.append(seg)
    tokens.extend(extract_domain_concepts(cleaned))
    return tokens


class BM25Index:
    """经典 Okapi BM25 稀疏检索器（k1=1.5, b=0.75）。"""

    def __init__(self, docs_tokens: list[list[str]], *, k1: float = 1.5, b: float = 0.75) -> None:
        self.k1 = k1
        self.b = b
        self.num_docs = len(docs_tokens)
        self.doc_lens = [len(toks) for toks in docs_tokens]
        self.avg_dl = (sum(self.doc_lens) / self.num_docs) if self.num_docs else 1.0
        self.tfs: list[Counter[str]] = [Counter(toks) for toks in docs_tokens]
        df: Counter[str] = Counter()
        for tf in self.tfs:
            for term in tf:
                df[term] += 1
        self.idf: dict[str, float] = {
            term: math.log(1.0 + (self.num_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def score_all(self, query_tokens: list[str]) -> list[float]:
        if not self.num_docs or not query_tokens:
            return [0.0] * self.num_docs
        unique_terms = list(dict.fromkeys(query_tokens))
        scores = [0.0] * self.num_docs
        for idx, tf in enumerate(self.tfs):
            dl = self.doc_lens[idx]
            norm = 1.0 - self.b + self.b * (dl / max(self.avg_dl, 1e-6))
            total = 0.0
            for term in unique_terms:
                freq = tf.get(term, 0)
                if not freq:
                    continue
                idf = self.idf.get(term, 0.0)
                denom = freq + self.k1 * norm
                total += idf * (freq * (self.k1 + 1.0)) / max(denom, 1e-6)
            scores[idx] = total
        return scores


def _feature_hash_embed(text: str, dims: int = 1024) -> list[float]:
    """确定性多粒度有符号特征哈希语义向量（char 1/2/3-gram + 领域概念加权）。"""
    vec = [0.0] * dims
    cleaned = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not cleaned:
        return vec

    def _add(feat: str, weight: float) -> None:
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dims
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign * weight

    for seg in re.findall(r"[\u4e00-\u9fff]+|[a-z0-9_.-]+", cleaned):
        if seg in _ZH_STOPWORDS:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]+", seg):
            if len(seg) == 1:
                _add(f"c1:{seg}", 0.5)
            else:
                for n, w in ((2, 1.0), (3, 0.8)):
                    if len(seg) >= n:
                        for i in range(len(seg) - n + 1):
                            gram = seg[i : i + n]
                            if gram not in _ZH_STOPWORDS:
                                _add(f"c{n}:{gram}", w)
        else:
            _add(f"w:{seg}", 1.4)

    for concept in extract_domain_concepts(cleaned):
        _add(f"concept:{concept}", 3.5)

    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 1e-9:
        inv = 1.0 / norm
        return [v * inv for v in vec]
    return vec


def _cosine(a: list[float], b: list[float]) -> float:
    if len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b, strict=True))


def _external_embeddings(texts: list[str]) -> list[list[float]] | None:
    """当显式配置 EMBEDDING_API_KEY + EMBEDDING_BASE_URL + EMBEDDING_MODEL 时调用远程向量接口。"""
    api_key = (os.environ.get("EMBEDDING_API_KEY") or "").strip()
    base_url = (os.environ.get("EMBEDDING_BASE_URL") or "").strip().rstrip("/")
    model = (os.environ.get("EMBEDDING_MODEL") or "").strip()
    if not (api_key and base_url and model):
        return None
    try:
        import httpx

        with httpx.Client(timeout=8.0) as client:
            resp = client.post(
                f"{base_url}/embeddings",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": model, "input": texts},
            )
            if resp.status_code != 200:
                logger.warning("external embeddings returned status=%s; fallback to local semantic", resp.status_code)
                return None
            data = resp.json().get("data") or []
            if len(data) != len(texts):
                return None
            ordered = sorted(data, key=lambda item: int(item.get("index", 0)))
            vectors: list[list[float]] = []
            for item in ordered:
                raw = [float(x) for x in item.get("embedding") or []]
                norm = math.sqrt(sum(v * v for v in raw))
                vectors.append([v / norm for v in raw] if norm > 1e-9 else raw)
            return vectors
    except Exception as exc:
        logger.warning("external embeddings failed (%s); fallback to local semantic", exc)
        return None


class DenseSemanticIndex:
    """语义向量索引：默认确定性特征哈希语义向量，可无缝切换外部 Embeddings API。"""

    def __init__(self, texts: list[str]) -> None:
        ext = _external_embeddings(texts) if texts else None
        self.using_external = ext is not None
        self.vectors = ext if ext is not None else [_feature_hash_embed(t) for t in texts]

    def score_all(self, query: str) -> list[float]:
        if not self.vectors:
            return []
        q_vec: list[float] | None = None
        if self.using_external:
            ext_q = _external_embeddings([query])
            if ext_q and len(ext_q[0]) == len(self.vectors[0]):
                q_vec = ext_q[0]
        if q_vec is None:
            if self.using_external:
                # 远程向量在线失败时即时重算本地向量的回退分数
                local_vecs = [_feature_hash_embed(t) for t in getattr(self, "_raw_texts", [])]
                if len(local_vecs) == len(self.vectors):
                    q_local = _feature_hash_embed(query)
                    return [max(0.0, _cosine(q_local, v)) for v in local_vecs]
            q_vec = _feature_hash_embed(query)
        return [max(0.0, _cosine(q_vec, vec)) for vec in self.vectors]


class HybridRetriever:
    """BM25 + 语义向量 + Reciprocal Rank Fusion (RRF) 混合检索器。"""

    def __init__(
        self,
        chunks: list[DocumentChunk],
        *,
        bm25_weight: float = 0.5,
        dense_weight: float = 0.5,
        rrf_k: int = 60,
    ) -> None:
        self.chunks = list(chunks)
        self.bm25_weight = float(bm25_weight)
        self.dense_weight = float(dense_weight)
        self.rrf_k = max(1, int(rrf_k))
        texts = [f"{c.title}\n{c.content}" for c in self.chunks]
        self._bm25 = BM25Index([tokenize_zh_en(t) for t in texts])
        self._dense = DenseSemanticIndex(texts)
        self._dense._raw_texts = texts  # type: ignore[attr-defined]

    def search(
        self,
        query: str,
        *,
        top_k: int = 3,
        mode: Literal["hybrid", "bm25", "dense"] = "hybrid",
        min_dense_score: float = 0.12,
    ) -> list[RetrievedChunk]:
        clean = (query or "").strip()
        if not clean or not self.chunks:
            return []

        q_tokens = tokenize_zh_en(clean)
        bm25_scores = self._bm25.score_all(q_tokens)
        dense_scores = self._dense.score_all(clean)

        if mode == "bm25":
            order = [i for i in sorted(range(len(self.chunks)), key=lambda idx: bm25_scores[idx], reverse=True) if bm25_scores[i] > 0]
            return [
                self._build_result(idx, bm25_scores[idx], dense_scores[idx], bm25_scores[idx])
                for idx in order[:top_k]
            ]

        if mode == "dense":
            order = [
                i
                for i in sorted(range(len(self.chunks)), key=lambda idx: dense_scores[idx], reverse=True)
                if dense_scores[i] >= min_dense_score
            ]
            return [
                self._build_result(idx, bm25_scores[idx], dense_scores[idx], dense_scores[idx])
                for idx in order[:top_k]
            ]

        # 混合模式：过滤双路均无意义匹配的噪音文档，再做 RRF 融合
        bm25_ranked = [
            idx
            for idx in sorted(range(len(self.chunks)), key=lambda i: bm25_scores[i], reverse=True)
            if bm25_scores[idx] >= 0.6
        ]
        dense_ranked = [
            idx
            for idx in sorted(range(len(self.chunks)), key=lambda i: dense_scores[i], reverse=True)
            if dense_scores[idx] >= min_dense_score
        ]
        bm25_rank = {idx: rank + 1 for rank, idx in enumerate(bm25_ranked)}
        dense_rank = {idx: rank + 1 for rank, idx in enumerate(dense_ranked)}
        candidates = set(bm25_rank) | set(dense_rank)
        if not candidates:
            return []

        fused: list[tuple[int, float]] = []
        for idx in candidates:
            score = 0.0
            if idx in bm25_rank:
                score += self.bm25_weight / (self.rrf_k + bm25_rank[idx])
            if idx in dense_rank:
                score += self.dense_weight / (self.rrf_k + dense_rank[idx])
            # 轻微连续分数 tie-breaker，区分同 RRF 排名段落
            score += 1e-4 * dense_scores[idx] + 1e-5 * min(bm25_scores[idx], 20.0)
            fused.append((idx, score))

        fused.sort(key=lambda item: item[1], reverse=True)
        return [
            self._build_result(idx, bm25_scores[idx], dense_scores[idx], rrf)
            for idx, rrf in fused[:top_k]
        ]

    def _build_result(self, idx: int, bm25_s: float, dense_s: float, rrf_s: float) -> RetrievedChunk:
        chunk = self.chunks[idx]
        return RetrievedChunk(
            id=chunk.id,
            title=chunk.title,
            content=chunk.content,
            source=chunk.source,
            metadata=dict(chunk.metadata),
            bm25_score=round(float(bm25_s), 4),
            dense_score=round(float(dense_s), 4),
            rrf_score=round(float(rrf_s), 6),
        )
