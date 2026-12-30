# -*- coding: utf-8 -*-
"""
混合检索问答模块
================
流程：分析问题 → 查结构化库（精准数据）+ 查向量库（原文片段）→ 拼接上下文 → 大模型生成 → 溯源标注。

设计理念：
  "结构化的归结构化，语义的归语义"——
  问评分/数量，查表；问结论/原因，找原文。最后让大模型综合两边。
"""

import re
from code.config import RETRIEVAL_TOP_K
from code.knowledge.structured_db import StructuredDB
from code.knowledge.vector_db import VectorDB
from code.utils.llm_client import call_llm
from code.extractor import prompts
from .query_analyzer import analyze_query


def _safe(val):
    """将nan/None/'nan'字符串替换为'无'，避免context中出现不可读的nan。"""
    if val is None:
        return '无'
    # float('nan') != float('nan') 是判断nan的标准技巧
    if isinstance(val, float) and val != val:
        return '无'
    if str(val).strip().lower() == 'nan':
        return '无'
    return val


def answer_question(question: str, sdb: StructuredDB, vdb: VectorDB,
                    top_k: int = RETRIEVAL_TOP_K) -> dict:
    """
    对单个问题返回答案 + 溯源证据链。
    返回：{"question": 问题, "answer": 答案, "evidence": [{document, section, text}, ...]}
    """
    # ========== 1. 问题分析 ==========
    cond = analyze_query(question)
    # 根据知识库实际最新年份，校准"近3年"这类相对时间
    if cond["year_range"] and sdb.scores_df is not None and not sdb.scores_df.empty:
        max_year = int(sdb.scores_df["report_year"].max())
        n = cond["year_range"][1] - cond["year_range"][0] + 1
        cond["year_range"] = (max_year - n + 1, max_year)

    # ========== 2. 结构化检索 ==========
    struct_hits = []
    if cond["intent"] in ["score", "count", "trend"] or cond["dtype"]:
        # 查评分表
        df = sdb.query_scores(
            bridge=cond["bridge"] or None,
            year=cond["years"][0] if cond["years"] else None,
            year_range=cond["year_range"],
        )
        for _, row in df.iterrows():
            struct_hits.append({
                "text": f"{_safe(row['bridge_name'])} {_safe(row['report_date'])}检测：总体评分{_safe(row['总体评分'])}({_safe(row['总体等级'])})，"
                        f"上部{_safe(row['上部结构评分'])}({_safe(row['上部结构等级'])})，"
                        f"下部{_safe(row['下部结构评分'])}({_safe(row['下部结构等级'])})，"
                        f"桥面系{_safe(row['桥面系评分'])}({_safe(row['桥面系等级'])})",
                "source": "structured",
                "doc_name": row["doc_name"],
                "section": "评分汇总",
                "bridge_name": row["bridge_name"],
            })
        # 查病害表
        ddf = sdb.query_diseases(
            bridge=cond["bridge"] or None,
            dtype=cond["dtype"] or None,
            year_range=cond["year_range"],
        )
        for _, row in ddf.iterrows():
            struct_hits.append({
                "text": f"{_safe(row['bridge_name'])} {_safe(row['report_year'])}年 [{_safe(row['part'])}] {_safe(row['dtype'])}：{_safe(row['desc'])}",
                "source": "structured",
                "doc_name": row["doc_name"],
                "section": row.get("section", "病害表"),
                "bridge_name": row["bridge_name"],
            })

    # ========== 3. 向量语义检索 ==========
    vec_hits = vdb.search(
        question,
        top_k=top_k,
        bridge_filter=cond["bridge"] or None,
    )
    for h in vec_hits:
        h["source"] = "vector"

    # ========== 4. 结果融合、去重、编号 ==========
    all_hits = struct_hits + vec_hits
    seen = set()
    merged = []
    for h in all_hits:
        key = h["text"][:80]
        if key in seen:
            continue
        seen.add(key)
        merged.append(h)
    merged = merged[:top_k]  # 最多取 top_k 条

    # ========== 5. 构造 Prompt 并调用大模型 ==========
    context_lines = []
    # 如果检索带了年份范围，在context最前面明确告知LLM，避免它以当前年份为基准理解"近N年"
    if cond["year_range"]:
        context_lines.append(f"[检索范围] 年份：{cond['year_range'][0]}年至{cond['year_range'][1]}年")
    for i, h in enumerate(merged, 1):
        context_lines.append(f"[{i}] 文档《{h['doc_name']}》（{h.get('section','正文')}）：\n{h['text'][:600]}")
    context = "\n\n".join(context_lines)

    prompt = prompts.QA_PROMPT.format(question=question, context=context)
    raw_answer = call_llm(prompt)

    # ========== 6. 解析答案与溯源 ==========
    evidence_ids = re.findall(r"\[(\d+)\]", raw_answer)
    evidences = []
    for eid in evidence_ids:
        idx = int(eid) - 1
        if 0 <= idx < len(merged):
            h = merged[idx]
            evidences.append({
                "document": h["doc_name"],
                "section": h.get("section", ""),
                "text": h["text"][:200] + ("..." if len(h["text"]) > 200 else ""),
            })
    # 去重
    evidences = [dict(t) for t in {tuple(sorted(e.items())) for e in evidences}]

    # 清理答案中的 [编号] 标注（最终答案只留干净文本）
    clean_answer = re.sub(r"\s*\[\d+\]\s*", " ", raw_answer).strip()

    return {
        "question": question,
        "answer": clean_answer,
        "evidence": evidences,
    }
