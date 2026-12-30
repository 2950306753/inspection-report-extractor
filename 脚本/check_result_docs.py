# -*- coding: utf-8 -*-
"""决赛结果结构检查：22份同名DOCX、三表3/4/7列、表头、摘要一致性。

只读检查，不修改任何文件；不宣称语义正确性。
运行：py -3.13 -B 脚本/check_result_docs.py [--result-dir result] [--reports-dir 测试集/赛题一第1阶段测试集]
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True

BRIEF_ROWS = 17
BRIEF_HEADER = ["字段", "示例", "说明"]
SUGGESTION_COLS, DISEASE_COLS = 4, 7
SUMMARY_RE = re.compile(r"^(\d+)条立即处置、(\d+)条尽快维修、(\d+)条预防性养护$")
CATEGORIES = ("立即处置", "尽快维修", "预防性养护")
SOFT_FIELDS = ("总体结论", "主要风险点", "病害发展趋势与具体说明", "建议")


def check_one(path: Path) -> list:
    from docx import Document
    problems = []
    doc = Document(str(path))
    if len(doc.tables) != 3:
        return [f"表数={len(doc.tables)}，应为3"]
    cols = [len(t.columns) for t in doc.tables]
    if cols != [3, SUGGESTION_COLS, DISEASE_COLS]:
        problems.append(f"列数={cols}，应为[3,4,7]")
    t0 = doc.tables[0]
    if len(t0.rows) != BRIEF_ROWS:
        problems.append(f"首表行数={len(t0.rows)}，应为{BRIEF_ROWS}")
    header = [c.text.strip() for c in t0.rows[0].cells]
    if header != BRIEF_HEADER:
        problems.append(f"首表表头={header}，应为{BRIEF_HEADER}")
    fields = {row.cells[0].text.strip(): row.cells[1].text.strip() for row in t0.rows[1:]}
    # 马桑溪等按主桥/引桥整体评定的特大桥，报告本身无分部评分表；
    # 留空忠于原文，补数即造数，因此仅记注意不算失败。
    advisory = []
    for field in ("上部结构评分", "上部结构等级", "下部结构评分", "下部结构等级",
                  "桥面系评分", "桥面系等级"):
        if not fields.get(field, "").strip():
            advisory.append(f"分部字段为空（源报告无分部评分）：{field}")
    for field in SOFT_FIELDS:
        if not fields.get(field, "").strip():
            problems.append(f"软字段为空：{field}")
    for field in ("桥梁名称", "报告日期", "总体评分", "总体等级",
                  "上一次总体评分", "上一次总体等级"):
        if not fields.get(field, "").strip():
            problems.append(f"字段为空：{field}")
    for field, value in fields.items():
        if value.strip() and field not in ("桥梁名称", "报告日期"):
            continue
    for advisory_note in advisory:
        print(f"注意 {path.stem}：{advisory_note}")

    suggestions = [[c.text.strip() for c in r.cells] for r in doc.tables[1].rows[1:]]
    counts = {c: 0 for c in CATEGORIES}
    for row in suggestions:
        if len(row) >= 2 and row[1] in counts:
            counts[row[1]] += 1
        else:
            problems.append(f"建议类别异常：{row[:2]}")
    summary_match = SUMMARY_RE.match(fields.get("建议", ""))
    if not summary_match:
        problems.append(f"建议概述格式不符：{fields.get('建议', '')!r}")
    elif [int(x) for x in summary_match.groups()] != [counts[c] for c in CATEGORIES]:
        problems.append(f"建议概述{summary_match.groups()}与明细计数{[counts[c] for c in CATEGORIES]}不一致")

    diseases = doc.tables[2]
    for r in diseases.rows[1:]:
        values = [c.text.strip() for c in r.cells]
        for idx, name in ((4, "是否新增"), (5, "上一次定检状态"), (6, "发展程度")):
            if not values[idx]:
                problems.append(f"病害第{values[0]}行{name}为空")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result-dir", type=Path, default=ROOT / "result")
    parser.add_argument("--reports-dir", type=Path,
                        default=ROOT / "测试集" / "赛题一第1阶段测试集")
    args = parser.parse_args()
    stems = {p.stem for p in args.reports_dir.iterdir()
             if p.suffix.lower() in (".doc", ".docx")
             and not p.name.startswith("~$")}
    outputs = {p.stem: p for p in args.result_dir.glob("*.docx")}
    problems = []
    missing = sorted(stems - set(outputs))
    extra = sorted(set(outputs) - stems)
    if missing:
        problems.append(f"缺少结果：{missing}")
    if extra:
        problems.append(f"多余结果：{extra}")
    for stem in sorted(set(outputs) & stems):
        try:
            issues = check_one(outputs[stem])
        except Exception as exc:  # 损坏文件也要报全名单，不让单个异常中断
            issues = [f"打开失败：{type(exc).__name__}: {exc}"]
        if issues:
            problems.append(f"{stem}：" + "；".join(issues))
        else:
            print(f"OK {stem}")
    if problems:
        print("\n".join("问题 " + p for p in problems), file=sys.stderr)
        return 1
    print(f"全部通过：{len(outputs)} 份结构检查；不构成语义正确性证明。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
