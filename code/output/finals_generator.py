# -*- coding: utf-8 -*-
"""离线导出赛事要求的同名 DOCX；不导入配置、解析器或在线模型。"""

import argparse
import json
import sys
from pathlib import Path

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CACHE = PROJECT_ROOT / "result" / "pred_test_cache.json"
DEFAULT_OUTPUT = PROJECT_ROOT / "result"

FIELD_DESCRIPTIONS = {
    "桥梁名称": "桥梁全称",
    "报告日期": "报告出具日期",
    "总体评分": "总体技术状况评分",
    "总体等级": "总体技术状况等级",
    "上部结构评分": "上部结构技术状况评分",
    "上部结构等级": "上部结构技术状况等级",
    "下部结构评分": "下部结构技术状况评分",
    "下部结构等级": "下部结构技术状况等级",
    "桥面系评分": "桥面系技术状况评分",
    "桥面系等级": "桥面系技术状况等级",
    "上一次总体评分": "上一次定检总体技术状况评分",
    "上一次总体等级": "上一次定检总体技术状况等级",
    "病害发展趋势与具体说明": "与上一次定检相比病害的发展趋势和定量描述。",
    "总体结论": "总体结论的简要说明",
    "主要风险点": "比较严重或突出的病害描述",
    "建议": "显示建议的情况说明，比如有几条需要立即处置的",
}
BRIEF_FIELDS = list(FIELD_DESCRIPTIONS)
SUGGESTION_FIELDS = ["序号", "建议类别", "建议内容", "病害部位"]
DISEASE_FIELDS = ["序号", "病害部位", "病害类型", "病害描述", "是否新增", "上一次定检状态", "发展程度"]


def load_checkpoint(path, missing_ok=False):
    """兼容裸预测缓存和现有 entity_extraction/qa_results 结果快照。"""
    path = Path(path)
    if missing_ok and not path.exists():
        return {}
    with path.open(encoding="utf-8-sig") as stream:
        data = json.load(stream)
    if isinstance(data, dict) and "entity_extraction" in data and "qa_results" in data:
        data = data["entity_extraction"]
    if not isinstance(data, dict) or any(not isinstance(v, dict) for v in data.values()):
        raise ValueError("checkpoint 必须是 {报告原名: 提取结果} 字典")
    return data


def output_filename(doc_name):
    """保留原始 stem，不静默改名或追加‘信息提取报告’。"""
    if (not isinstance(doc_name, str) or not doc_name or doc_name in (".", "..")
            or any(c in '\\/:*?"<>|' or ord(c) < 32 for c in doc_name)):
        raise ValueError(f"报告名不能安全用作同名文件：{doc_name!r}")
    if doc_name.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL", *[f"{p}{i}" for p in ("COM", "LPT") for i in range(1, 10)]}:
        raise ValueError(f"报告名是 Windows 保留名称：{doc_name!r}")
    return doc_name + ".docx"


def validate_extraction(pred):
    """仅检查可导出的结构；不猜测空建议是否真实、也不改写评级。"""
    for key, kind in (("brief_info", dict), ("suggestions", list), ("diseases", list), ("sections", dict)):
        if not isinstance(pred.get(key), kind):
            raise ValueError(f"{key} 缺失或类型错误")
    missing = [field for field in BRIEF_FIELDS if field not in pred["brief_info"]]
    if missing:
        raise ValueError("brief_info 缺少字段：" + "、".join(missing))
    for key in ("suggestions", "diseases"):
        if any(not isinstance(row, dict) for row in pred[key]):
            raise ValueError(f"{key} 明细必须是字典列表")


def incomplete_reasons(pred):
    """提示已有缓存可能不完整；空建议是待复核项，不等价于提取失败。"""
    try:
        validate_extraction(pred)
    except ValueError as exc:
        return [str(exc)]
    reasons = []
    if pred.get("errors") or pred.get("_errors"):
        reasons.append("缓存带有 errors/_errors")
    for field in ("总体结论", "主要风险点", "病害发展趋势与具体说明"):
        if not str(pred["brief_info"].get(field) or "").strip():
            reasons.append(field + "为空")
    if not str(pred["sections"].get("详细结论") or "").strip():
        reasons.append("详细结论为空")
    return reasons


def warn_cached(doc_name, pred):
    reasons = incomplete_reasons(pred)
    if not pred.get("suggestions"):
        reasons.append("建议明细为空，需核对原文")
    if reasons:
        print(f"[缓存待复核] {doc_name}：{'；'.join(reasons)}；保留缓存，不自动重提取", file=sys.stderr)


def _set_cell(cell, text, bold=False):
    cell.text = ""
    run = cell.paragraphs[0].add_run("" if text is None else str(text))
    run.bold = bold
    run.font.size = Pt(10)


def _add_table(doc, headers, rows):
    table = doc.add_table(rows=1, cols=len(headers))
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    margins = OxmlElement("w:tblCellMar")
    for edge in ("top", "left", "bottom", "right"):
        margin = OxmlElement("w:" + edge)
        margin.set(qn("w:w"), "80" if edge in ("top", "bottom") else "100")
        margin.set(qn("w:type"), "dxa")
        margins.append(margin)
    table._tbl.tblPr.append(margins)
    for cell, header in zip(table.rows[0].cells, headers):
        _set_cell(cell, header, bold=True)
    table.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    for values in rows:
        row = table.add_row()
        for cell, value in zip(row.cells, values):
            _set_cell(cell, value)
    for row in table.rows:
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
    return table


def gen_one_doc(doc_name, pred, out_dir):
    """每份固定三张表，空明细仍保留表头；原始缓存不被修改。"""
    filename = output_filename(doc_name)
    validate_extraction(pred)
    brief, sections = pred["brief_info"], pred["sections"]
    doc = Document()
    normal = doc.styles["Normal"]
    normal.font.name = "宋体"
    normal._element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "宋体")
    normal.paragraph_format.line_spacing = 1.3
    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run(f"{brief.get('桥梁名称') or doc_name} · 信息提取报告")
    run.bold, run.font.size = True, Pt(14)

    doc.add_heading("1、简要信息", level=1)
    _add_table(doc, ["字段", "示例", "说明"],
               [[field, brief.get(field, ""), FIELD_DESCRIPTIONS[field]] for field in BRIEF_FIELDS])
    doc.add_heading("2、详细信息", level=1)
    doc.add_heading("（1）详细结论", level=2)
    seen = set()
    for value in [sections.get("详细结论", ""), brief.get("总体结论", ""),
                  brief.get("病害发展趋势与具体说明", ""), brief.get("主要风险点", "")]:
        text = str(value or "").strip()
        if text and text not in seen:
            doc.add_paragraph(text)
            seen.add(text)
    for field in ("病害成因", "安全影响", "处置建议"):
        if sections.get(field):
            doc.add_heading(field, level=3)
            doc.add_paragraph(str(sections[field]))

    for title, fields, entries in [
        ("（2）建议明细", SUGGESTION_FIELDS, pred["suggestions"]),
        ("（3）病害列表", DISEASE_FIELDS, pred["diseases"]),
    ]:
        doc.add_heading(title, level=2)
        rows = [[entry.get(field, i if field == "序号" else "") for field in fields]
                for i, entry in enumerate(entries, 1)]
        _add_table(doc, fields, rows)
    # 显式写入 OOXML，避免 Word/LibreOffice 对继承样式的解释差异。
    for paragraph in doc.paragraphs:
        paragraph.paragraph_format.line_spacing = 1.3
        if paragraph.style.name.startswith("Heading"):
            paragraph.paragraph_format.keep_with_next = True
        elif paragraph is not title and paragraph.alignment != WD_ALIGN_PARAGRAPH.CENTER:
            paragraph.paragraph_format.first_line_indent = Pt(20)
            paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    paragraph.paragraph_format.line_spacing = 1.3
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / filename
    doc.save(str(out_path))
    return str(out_path)


def export_results(predictions, out_dir):
    if not predictions:
        raise ValueError("checkpoint 中没有可导出的报告")
    names = [output_filename(name).casefold() for name in predictions]
    if len(set(names)) != len(names):
        raise ValueError("存在大小写冲突的同名报告，拒绝覆盖")
    paths, errors = [], []
    for name, pred in predictions.items():
        warn_cached(name, pred)
        try:
            paths.append(gen_one_doc(name, pred, out_dir))
        except Exception as exc:
            errors.append(f"{name}：{exc}")
    print(f"DOCX 导出：{len(paths)}/{len(predictions)}，目录：{Path(out_dir).resolve()}")
    if errors:
        raise ValueError("部分 DOCX 导出失败：\n" + "\n".join(errors))
    return paths


def main(argv=None):
    parser = argparse.ArgumentParser(description="从本地 checkpoint 离线生成同名 DOCX，不调用模型")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)
    try:
        export_results(load_checkpoint(args.cache), args.output)
    except (OSError, ValueError) as exc:
        print(f"导出失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
