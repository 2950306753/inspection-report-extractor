# -*- coding: utf-8 -*-
"""
结果格式校验模块
================
作用：在提交前自动检查 result.json 是否满足官方硬性要求，
     把可能的格式错误消灭在上传之前。

检查项：
  ① 编码必须是 UTF-8 无 BOM
  ② 顶层字段必须是 entity_extraction + qa_results
  ③ entity_extraction 的每份报告必须有 4 个标准子结构
  ④ 16 个简要信息字段一个不能少
  ⑤ 枚举值必须在允许范围内（A/B/C/D级、立即处置/尽快维修/预防性养护 等）
  ⑥ qa_results 的每条必须有 question_id/question/answer/evidence 四字段
"""

import json

from code.config import (BRIEF_INFO_FIELDS, SUGGESTION_CATEGORY_ENUM,
                    IS_NEW_ENUM, GRADE_ENUM)


def validate_result(json_path: str) -> tuple:
    """
    校验 result.json。
    返回 (是否通过, 错误列表)。错误为空列表表示全部通过。
    """
    errors = []

    # ---- ① 编码检查 ----
    with open(json_path, "rb") as f:
        raw = f.read(3)
    if raw == b"\xef\xbb\xbf":
        errors.append("文件是 UTF-8 带 BOM 编码，官方要求无 BOM，请重新保存")

    # ---- 读入 JSON ----
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        return False, [f"JSON 解析失败：{e}"]

    # ---- ② 顶层字段检查 ----
    for key in ["entity_extraction", "qa_results"]:
        if key not in data:
            errors.append(f"缺少顶层字段：{key}")

    # ---- ③ 实体抽取部分逐文档检查 ----
    entity = data.get("entity_extraction", {})
    for doc_name, result in entity.items():
        for sub in ["brief_info", "suggestions", "diseases", "sections"]:
            if sub not in result:
                errors.append(f"[{doc_name}] 缺少子结构：{sub}")

        # ④ 简要信息 16 字段
        brief = result.get("brief_info", {})
        for field in BRIEF_INFO_FIELDS:
            if field not in brief:
                errors.append(f"[{doc_name}] brief_info 缺少字段：{field}")

        # ⑤ 枚举值校验
        for field in ["总体等级", "上部结构等级", "下部结构等级", "桥面系等级"]:
            val = brief.get(field, "")
            if val and val not in GRADE_ENUM:
                errors.append(f"[{doc_name}] {field} 枚举值非法：'{val}'，应为 {GRADE_ENUM}")

        for s in result.get("suggestions", []):
            cat = s.get("建议类别", "")
            if cat not in SUGGESTION_CATEGORY_ENUM:
                errors.append(f"[{doc_name}] 建议类别非法：'{cat}'")

        for d in result.get("diseases", []):
            val = d.get("是否新增", "")
            if val and val not in IS_NEW_ENUM:
                errors.append(f"[{doc_name}] 是否新增非法：'{val}'")

    # ---- ⑥ 问答结果检查 ----
    for i, qa in enumerate(data.get("qa_results", [])):
        for field in ["question_id", "question", "answer", "evidence"]:
            if field not in qa:
                errors.append(f"qa_results[{i}] 缺少字段：{field}")
        for j, ev in enumerate(qa.get("evidence", [])):
            for field in ["document", "section", "text"]:
                if field not in ev:
                    errors.append(f"qa_results[{i}].evidence[{j}] 缺少字段：{field}")

    passed = len(errors) == 0
    return passed, errors
