# -*- coding: utf-8 -*-
"""
结果生成模块
============
作用：把实体抽取和问答结果，组装成官方要求的标准格式文件：
  ① result.json  —— 平台自动评测用的结构化结果
  ② 信息提取报告 docx —— 供人工复核的 Word 版（与官方标签格式完全一致）

输出 JSON 结构（严格对齐官方标签）：
{
  "entity_extraction": {
    "文档名（不含扩展名）": {
      "brief_info": {...},
      "suggestions": [...],
      "diseases": [...],
      "sections": {...}
    }, ...
  },
  "qa_results": [
    {"question_id": "...", "question": "...", "answer": "...", "evidence": [...]},
    ...
  ]
}
"""

import os
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

from code.config import RESULT_DIR, LLM_CONFIG, BASE_DIR
from code.extractor.entity_extractor import extract_one_report
from code.qa.hybrid_qa import answer_question

# 打印锁：多线程同时 print 会搅在一起，加锁让输出一行一行来
_print_lock = threading.Lock()

# 提取结果缓存目录：每份报告提取完立刻存盘，中途断了重跑能续上
EXTRACT_CACHE_DIR = os.path.join(BASE_DIR, "cache", "extract")
os.makedirs(EXTRACT_CACHE_DIR, exist_ok=True)


def _extract_cache_path(doc_name: str) -> str:
    """提取结果缓存文件路径（文件名做安全处理）"""
    safe = "".join(c if c not in '\\/:*?"<>|' else "_" for c in doc_name)
    return os.path.join(EXTRACT_CACHE_DIR, f"{safe}.json")


def _load_extract_cache(doc_name: str):
    """读单份报告的提取缓存，没有则返回 None"""
    p = _extract_cache_path(doc_name)
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def _save_extract_cache(doc_name: str, data: dict):
    """把单份报告的提取结果写进缓存"""
    try:
        with open(_extract_cache_path(doc_name), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        print(f"[result_generator] 缓存写入失败 {doc_name}: {e}")


# ============================================================
# 1. 单份报告的完整信息提取
# ============================================================
def extract_all_reports(reports: list, use_llm: bool = True) -> dict:
    """
    对一批报告提取信息，返回 entity_extraction 字典：{文档名: 提取结果}

    提速手段：LLM 模式下开多线程并发（每份报告要调 3 次模型，单次约 80 秒，
    串行 92 份要 6 小时，6 路并发约 1 小时）。并发数在 config 里调。
    纯规则模式（use_llm=False）不调模型，毫秒级完成，直接串行。
    """

    def _extract_one(report):
        """提取单份报告，失败时返回占位空结果（保证最后不少文件）。
        带断点续跑：有缓存直接读缓存，提取成功立刻写缓存。
        注意：缓存只在 LLM 模式下读写——规则模式的占位结果（LLM 字段为空）
        不允许进缓存，否则下次带 LLM 重跑会误读旧缓存，LLM 字段永远补不上。"""
        name = report["doc_name"]
        if use_llm:
            cached = _load_extract_cache(name)
            if cached is not None:
                return name, cached, None
        try:
            data = extract_one_report(report, use_llm=use_llm)
            if use_llm:
                _save_extract_cache(name, data)   # 成功立刻落盘，防中断白跑
            return name, data, None
        except Exception as e:
            return name, {
                "brief_info": {}, "suggestions": [], "diseases": [], "sections": {},
            }, str(e)

    if not use_llm:
        # 纯规则模式：不调模型，串行飞快
        results = {}
        for report in reports:
            print(f"[result_generator] 正在提取：{report['doc_name']}")
            name, data, err = _extract_one(report)
            results[name] = data
            if err:
                print(f"[result_generator] 提取失败 {name}: {err}")
        return results

    # LLM 模式：多线程并发
    workers = LLM_CONFIG.get("concurrency", 6)
    total = len(reports)
    print(f"[result_generator] 并发提取 {total} 份报告（{workers} 路并发，预计约 "
          f"{total * 4 // workers} 分钟）…")
    results = {}
    done_count = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_extract_one, r): r["doc_name"] for r in reports}
        for fut in as_completed(futures):
            name, data, err = fut.result()
            results[name] = data
            done_count += 1
            with _print_lock:
                if err:
                    print(f"[result_generator] ({done_count}/{total}) 提取失败 {name}: {err}")
                else:
                    print(f"[result_generator] ({done_count}/{total}) 完成 {name}")
    return results


# ============================================================
# 2. 问答结果批量生成
# ============================================================
def answer_questions(questions: list, sdb, vdb) -> list:
    """
    questions: [{"question_id": "...", "question": "..."}, ...]
    返回：[{"question_id","question","answer","evidence"}, ...]
    """
    results = []
    for q in questions:
        print(f"[result_generator] 正在回答：{q.get('question','')[:50]}")
        try:
            ans = answer_question(q["question"], sdb, vdb)
            ans["question_id"] = q.get("question_id", "")
            results.append(ans)
        except Exception as e:
            print(f"[result_generator] 问答失败 {q.get('question','')}: {e}")
            results.append({
                "question_id": q.get("question_id", ""),
                "question": q.get("question", ""),
                "answer": "该问题处理失败",
                "evidence": [],
            })
    return results


# ============================================================
# 3. 生成最终 JSON
# ============================================================
def save_result_json(entity_results: dict, qa_results: list,
                     filename: str = None) -> str:
    """
    生成最终提交的 result.json。
    编码：UTF-8 无 BOM（官方硬性要求）。
    """
    if filename is None:
        filename = f"result_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    out_path = os.path.join(RESULT_DIR, filename)

    output = {
        "entity_extraction": entity_results,
        "qa_results": qa_results,
    }

    # 手动以 UTF-8（不带 BOM）写入
    with open(out_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)

    print(f"[result_generator] 结果已保存：{out_path}")
    return out_path


# ============================================================
# 4. 生成 Word 版"信息提取报告"（用于 design/ 目录复核）
# ============================================================
def save_extraction_docx(doc_name: str, extraction: dict, out_dir: str) -> str:
    """
    按官方标签格式，生成一份"信息提取报告"docx。
    表格结构、字段顺序与官方标签完全一致。
    """
    from docx import Document
    from code.config import BRIEF_INFO_FIELDS

    doc = Document()
    doc.add_heading(f"{doc_name}-信息提取报告", level=0)

    # —— 简要信息表 ——
    doc.add_heading("1、简要信息", level=1)
    brief = extraction["brief_info"]
    table0 = doc.add_table(rows=len(BRIEF_INFO_FIELDS) + 1, cols=3)
    table0.style = "Table Grid"
    hdr = table0.rows[0].cells
    hdr[0].text, hdr[1].text, hdr[2].text = "字段", "内容", "说明"
    for i, field in enumerate(BRIEF_INFO_FIELDS, 1):
        row = table0.rows[i].cells
        row[0].text = field
        row[1].text = str(brief.get(field, ""))
        row[2].text = ""   # 说明列留空，官方也是留空的

    # —— 建议明细表 ——
    doc.add_heading("2、详细信息", level=1)
    doc.add_heading("（2）建议明细", level=2)
    suggestions = extraction["suggestions"]
    table1 = doc.add_table(rows=len(suggestions) + 1, cols=4)
    table1.style = "Table Grid"
    hdr = table1.rows[0].cells
    hdr[0].text, hdr[1].text, hdr[2].text, hdr[3].text = "序号", "建议类别", "建议内容", "病害部位"
    for i, s in enumerate(suggestions, 1):
        row = table1.rows[i].cells
        row[0].text = str(s.get("序号", i))
        row[1].text = str(s.get("建议类别", ""))
        row[2].text = str(s.get("建议内容", ""))
        row[3].text = str(s.get("病害部位", ""))

    # —— 病害列表 ——
    doc.add_heading("病害列表", level=2)
    diseases = extraction["diseases"]
    table2 = doc.add_table(rows=len(diseases) + 1, cols=7)
    table2.style = "Table Grid"
    hdr = table2.rows[0].cells
    for j, col in enumerate(["序号", "病害部位", "病害类型", "病害描述", "是否新增", "上一次定检状态", "发展程度"]):
        hdr[j].text = col
    for i, d in enumerate(diseases, 1):
        row = table2.rows[i].cells
        row[0].text = str(d.get("序号", i))
        row[1].text = str(d.get("病害部位", ""))
        row[2].text = str(d.get("病害类型", ""))
        row[3].text = str(d.get("病害描述", ""))
        row[4].text = str(d.get("是否新增", ""))
        row[5].text = str(d.get("上一次定检状态", ""))
        row[6].text = str(d.get("发展程度", ""))

    # —— 正文各节 ——
    sections = extraction["sections"]
    doc.add_heading("（1）详细结论", level=2)
    doc.add_paragraph(sections.get("详细结论", ""))
    doc.add_heading("病害成因", level=2)
    doc.add_paragraph(sections.get("病害成因", ""))
    doc.add_heading("处置建议", level=2)
    doc.add_paragraph(sections.get("处置建议", ""))
    doc.add_heading("安全影响", level=2)
    doc.add_paragraph(sections.get("安全影响", ""))

    # 文件名里不能有特殊字符，做个安全处理
    safe_name = "".join(c if c not in '\\/:*?"<>|' else "_" for c in doc_name)
    out_path = os.path.join(out_dir, f"{safe_name}-信息提取报告.docx")
    doc.save(out_path)
    return out_path
