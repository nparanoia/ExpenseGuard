"""按本公司当前生效制度做 Hybrid RAG 问答。

结合 BM25 + 语义向量 + RRF 检索制度原文段落与动态 PolicySetting 限额表，并返回可溯源引用。
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Literal

from backend.shared.categories import CATEGORIES
from backend.shared.rag import DocumentChunk, HybridRetriever

POLICY_PATH = Path(__file__).resolve().parent / "seeds" / "expense-policy.md"

_SUPPLEMENTAL_SECTIONS: tuple[tuple[str, str], ...] = (
    (
        "差旅大交通与退改签",
        "差旅大交通涵盖高铁、火车、航班与长途汽车等城际交通费用；高铁或机票退票手续费、改签费须上传对应 12306/航司电子凭证，进入二级人工与模型核查确认行程变更真实性，不得虚构差旅取消重复申报。",
    ),
    (
        "红字发票与多平台电子票据",
        "红字发票（负数发票/红冲发票）属于冲销凭证，系统第 1 层自动拦截并禁止报销。电子发票支持 XML、OFD、PDF 与照片截图 OCR 核验。",
    ),
)


@lru_cache(maxsize=1)
def _sectioned_raw_chunks() -> tuple[tuple[str, str], ...]:
    text = POLICY_PATH.read_text(encoding="utf-8")
    current_section = "总则"
    items: list[tuple[str, str]] = []
    for raw_block in re.split(r"\n\s*\n", text):
        chunk = raw_block.strip()
        if not chunk:
            continue
        if chunk.startswith("# "):
            current_section = chunk.removeprefix("# ").strip()
            continue
        if chunk.startswith("## "):
            lines = chunk.splitlines()
            current_section = lines[0].removeprefix("## ").strip()
            body = "\n".join(lines[1:]).strip()
            if body:
                items.append((current_section, body))
            continue
        items.append((current_section, chunk))
    items.extend(_SUPPLEMENTAL_SECTIONS)
    return tuple(items)


def _render_policy_chunks(company: dict | None) -> list[DocumentChunk]:
    raw_items = _sectioned_raw_chunks()
    if company is None:
        return [
            DocumentChunk(
                id=f"policy-{idx}",
                title=section,
                content=body,
                source="expense-policy.md",
                metadata={"section": section},
            )
            for idx, (section, body) in enumerate(raw_items)
        ]

    ranks = list(company.get("standards", {}).keys())
    std_header = "| 类别 | " + " | ".join(ranks) + " |"
    std_sep = "|---|" + "|".join("---:" for _ in ranks) + "|"
    std_rows = [std_header, std_sep]
    for category in CATEGORIES:
        cells = []
        for rank in ranks:
            val = company["standards"][rank].get(category)
            cells.append("禁用" if val is None else f"{val} 元")
        std_rows.append(f"| {category} | " + " | ".join(cells) + " |")
    standards_table = "\n".join(std_rows)

    ni_rows = ["| 职级 | 单次上限 | 年度上限 |", "|---|---:|---:|"]
    for rank in ranks:
        limits = company["no_invoice"][rank]
        ni_rows.append(f"| {rank} | {limits['single']} 元 | {limits['annual']} 元 |")
    no_invoice_table = "\n".join(ni_rows)

    threshold = company.get("rules", {}).get("investigation_threshold", "2000.00")

    chunks: list[DocumentChunk] = []
    for idx, (section, body) in enumerate(raw_items):
        rendered = body
        if body.startswith("单笔合计达到") and "补充核对" in body:
            rendered = (
                f"单笔合计达到 {threshold} 元时，除两级审批外，系统还会对照考勤、差旅和客户记录做补充核对。"
                "等于标准允许报销，超过标准不予报销。"
            )
        elif body.startswith("| 类别 |"):
            rendered = standards_table
        elif body.startswith("| 职级 |"):
            rendered = no_invoice_table
        chunks.append(
            DocumentChunk(
                id=f"policy-{idx}",
                title=section,
                content=rendered,
                source="expense-policy.md",
                metadata={"section": section},
            )
        )
    return chunks


@lru_cache(maxsize=1)
def _default_retriever() -> HybridRetriever:
    return HybridRetriever(_render_policy_chunks(None))


def ask_policy(
    question: str,
    company: dict | None = None,
    *,
    mode: Literal["hybrid", "bm25", "dense"] = "hybrid",
    top_k: int = 3,
) -> dict:
    """按 Hybrid RAG（BM25 + 向量 + RRF）检索制度原文与实时标准，并返回溯源引用。"""
    retriever = _default_retriever() if company is None else HybridRetriever(_render_policy_chunks(company))
    hits = retriever.search(question, top_k=top_k, mode=mode)
    if not hits:
        return {
            "answer": "制度原文里没有直接对上这个问题的段落。",
            "excerpts": [],
            "retrieval_mode": "hybrid_bm25_vector_rrf" if mode == "hybrid" else mode,
            "citations": [],
        }
    excerpts = [hit.content for hit in hits]
    citations = [
        {
            "id": hit.id,
            "section": hit.title,
            "excerpt": hit.content,
            "bm25_score": hit.bm25_score,
            "dense_score": hit.dense_score,
            "rrf_score": hit.rrf_score,
        }
        for hit in hits
    ]
    return {
        "answer": "根据本公司制度：\n" + "\n\n".join(excerpts),
        "excerpts": excerpts,
        "retrieval_mode": "hybrid_bm25_vector_rrf" if mode == "hybrid" else mode,
        "citations": citations,
    }
