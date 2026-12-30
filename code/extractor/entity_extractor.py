# -*- coding: utf-8 -*-
"""
实体抽取模块
============
作用：对每份报告生成一份完整的"信息提取"结果，字段与官方标签 100% 对齐。

策略（规则 + 大模型 混合）：
  - 表格里有的硬数据（评分、病害清单）→ 规则直接抽，零误差零成本
  - 需要理解归纳的软内容（结论、成因、建议）→ 调大模型生成
  - 病害的"是否新增/发展程度" → 大模型对比上一次检测原文判断

输出结构（对应官方标签的三张表）：
{
  "brief_info":  {16个简要信息字段},
  "suggestions": [{序号,建议类别,建议内容,病害部位}, ...],
  "diseases":    [{序号,病害部位,病害类型,病害描述,是否新增,上一次定检状态,发展程度}, ...],
  "sections":    {详细结论,病害成因,处置建议,安全影响},   # 正文部分
}
"""

import re
from code.config import (BRIEF_INFO_FIELDS, SUGGESTION_CATEGORY_ENUM,
                    NO_COMPARE_VALUE, DISEASE_SYNONYM_MAP)
from code.utils.llm_client import call_llm, extract_json, LLMTerminalError
from code.extractor import prompts


def extract_one_report(report: dict, use_llm: bool = True, errors: list = None) -> dict:
    """
    对单份报告做完整信息提取。
    参数：
        report  —— report_parser.parse_report() 的输出
        use_llm —— 是否调用大模型（False 时只出规则结果，用于无密钥调试）
        errors  —— 可选的 list，传入后每次 LLM 失败都会往里追加一条原因。
                   用途：批处理脚本据此判断"这份是不是残缺结果"，
                   失败就不写入断点续存缓存（如欠费时产出的空建议/默认三列）。
    """
    # ========== 第一步：规则抽取硬数据 ==========
    diseases = _build_disease_rows(report)       # 病害列表（先不含对比列）
    brief = _build_brief_info_skeleton(report)   # 简要信息骨架

    # 特殊排版兜底：整篇一张大表、没有病害明细表的老报告（layout=single_table），
    # 规则一条都抽不到。仅对这类报告用 LLM 从叙述正文补抽病害——
    # 其他 95% 的正常报告永远不走这个分支，不会被 LLM 噪声污染。
    if use_llm and report.get("layout") == "single_table" and not diseases:
        narrative = _llm_extract_narrative_diseases(report, errors)
        if narrative:
            diseases = narrative

    # ========== 第二步：跨期三列（是否新增/上次状态/发展程度）==========
    apply_compare_columns(report, diseases, errors, use_llm)

    if use_llm:
        # ---- 先调建议生成（建议明细是源数据，后面结论里的"建议概述"要从它统计）----
        advice = _llm_advice(report, diseases, errors)
        suggestions = advice.get("建议明细", [])
        sections = {
            "病害成因": advice.get("病害成因", ""),
            "处置建议": advice.get("处置建议", ""),
            "安全影响": advice.get("安全影响", ""),
        }

        # ---- 综合结论 + 病害发展趋势 ----
        conclusion = _llm_conclusion(report, diseases, errors)
        brief["总体结论"] = conclusion.get("总体结论", "")
        brief["主要风险点"] = conclusion.get("主要风险点", "")
        # 病害发展趋势：优先用 LLM 生成的对比分析；模型没返回时保底填"无对比数据"
        trend = conclusion.get("病害发展趋势与具体说明", "").strip()
        if trend:
            brief["病害发展趋势与具体说明"] = trend
        elif not report["previous"]["has_compare"]:
            brief["病害发展趋势与具体说明"] = NO_COMPARE_VALUE

        # ---- 【关键优化】建议概述从建议明细自动统计，确保两者完全一致 ----
        # 不再用 LLM 生成的"建议"字段（容易和明细对不上），直接从明细计数
        brief["建议"] = _build_advice_summary(suggestions)
    else:
        suggestions = []
        sections = {"病害成因": "", "处置建议": "", "安全影响": ""}
        brief["建议"] = "0条立即处置、0条尽快维修、0条预防性养护"

    # 内部字段不出现在最终结果里
    for d in diseases:
        d.pop("_prev_cell", None)
        d.pop("_rule_locked", None)


    # ========== 第三步：后处理归一化 ==========
    diseases = _normalize_diseases(diseases)
    suggestions = _normalize_suggestions(suggestions)
    brief["建议"] = _build_advice_summary(suggestions)

    # 详细结论正文（用规则拼一个保底版本；LLM 模式下可由结论字段组装）
    sections["详细结论"] = _compose_detail_conclusion(report, brief)

    return {
        "brief_info": brief,
        "suggestions": suggestions,
        "diseases": diseases,
        "sections": sections,
    }


# ------------------------------------------------------------
# 规则部分
# ------------------------------------------------------------
def _build_brief_info_skeleton(report: dict) -> dict:
    """用规则结果填简要信息的 16 个字段（结论类字段先留空，等 LLM）。"""
    s = report["scores"]
    prev = report["previous"]
    brief = {k: "" for k in BRIEF_INFO_FIELDS}
    brief["桥梁名称"] = report["bridge_name"]
    brief["报告日期"] = report["report_date"]
    for k in ["总体评分", "总体等级", "上部结构评分", "上部结构等级",
              "下部结构评分", "下部结构等级", "桥面系评分", "桥面系等级"]:
        brief[k] = s.get(k, "")
    brief["上一次总体评分"] = prev["prev_score"] or NO_COMPARE_VALUE
    brief["上一次总体等级"] = prev["prev_grade"] or NO_COMPARE_VALUE
    brief["病害发展趋势与具体说明"] = NO_COMPARE_VALUE if not prev["has_compare"] else ""
    return brief


def _build_disease_rows(report: dict) -> list:
    """
    把解析出的原始病害行整理成标签格式。
    序号规则：连续相同 (部位,类型) 的行合并为一个序号（与官方标签口径一致）。

    注意：不要在这里把多行合并成一行。实测（30 份基线离线预演）合并后
    召回 95.19%→76.92%、F1 90.77%→81.75%，是回归——官方标签的病害部位
    粒度比本报告解析出的更粗（同部位跨类型合并），按 (部位,类型) 合并对不上。
    """
    rows = []
    last_key = None
    seq = 0
    for d in report["diseases"]:
        part = _normalize_part(d["part"])
        dtype = _normalize_dtype(d["dtype"])
        key = (part, dtype)
        if key != last_key:
            seq += 1
            last_key = key
        rows.append({
            "序号": str(seq),
            "病害部位": part,
            "病害类型": dtype,
            "病害描述": d["desc"],
            # 形态A历史列原文（无历史列的报告为 None），三列规则判定要用
            "_prev_cell": d.get("_prev_cell"),
        })
    return rows


# 历史列单元格里"等于空"的各种写法（斜杠/破折号/"无"）——表示上次检查该处无记录
_PREV_EMPTY_RE = __import__("re").compile(r"^[\s/∕／\-—~～。.,，]+$")


def _fill_prev_cols_by_rule(rows: list) -> None:
    """
    形态A三列规则（就地修改 rows）：
    病害表本身带"上一次检查结果列"时（_prev_cell 不是 None）：
      · 上次单元格为空/斜杠  → 上一次定检未发现，是否新增=是
      · 上次单元格有实质内容  → 上一次定检已发现+本次病害类型，是否新增=否
        （即使写"已处治/未见明显病害发展"也算已发现——标签口径：上次就知道这病）
    发展程度统一填"无"：标签里 95% 的对比行发展程度就是"无"，
    极少数"有发展/加重"留给形态B LLM 或后续优化，规则不冒进。
    无历史列的报告（_prev_cell is None）不动，交给默认值/LLM。
    """
    for d in rows:
        pc = d.get("_prev_cell")
        if pc is None:
            continue
        d["_rule_locked"] = True
        if pc == "" or _PREV_EMPTY_RE.match(pc) or pc in ("无", "未记录"):
            d["是否新增"] = "是"
            d["上一次定检状态"] = "上一次定检未发现"
        else:
            d["是否新增"] = "否"
            d["上一次定检状态"] = "上一次定检已发现" + d.get("病害类型", "")
        d["发展程度"] = "无"


def apply_compare_columns(report: dict, diseases: list,
                          errors: list = None, use_llm: bool = True) -> None:
    """
    就地填充每条病害的跨期三列：
      ① 形态A规则先锁定（病害表带历史时期列的行）；
      ② use_llm=True 且报告有对比原文时，其余行交给 LLM 逐批判断（形态B）；
      ③ LLM 未覆盖/未启用的行填标签惯例默认值（否/无/无）。
    形态A行打 _rule_locked 标记（由调用方在用完后清除）。
    """
    _fill_prev_cols_by_rule(diseases)

    if not use_llm:
        for d in diseases:
            if not d.get("_rule_locked"):
                d["是否新增"] = "否"
                d["上一次定检状态"] = NO_COMPARE_VALUE
                d["发展程度"] = NO_COMPARE_VALUE
        return

    locked = {i for i, d in enumerate(diseases, 1) if d.get("_rule_locked")}
    need = [d for d in diseases if not d.get("_rule_locked")]
    has_compare = report["previous"].get("has_compare")
    compare_map = _llm_compare_diseases(
        report, diseases, errors, skip_indexes=locked) \
        if has_compare and need else {}
    for i, d in enumerate(diseases, 1):
        if d.get("_rule_locked"):
            continue
        cmp = compare_map.get(i)
        if cmp:
            d["是否新增"] = cmp.get("是否新增", "否")
            d["上一次定检状态"] = cmp.get("上一次定检状态", NO_COMPARE_VALUE)
            d["发展程度"] = cmp.get("发展程度", "无") or "无"
        else:
            d["是否新增"] = "否"
            d["上一次定检状态"] = NO_COMPARE_VALUE
            d["发展程度"] = NO_COMPARE_VALUE


def _llm_extract_narrative_diseases(report: dict, errors: list = None) -> list:
    """
    【仅用于 layout=single_table 的特殊报告】病害不在明细表里，
    而是写在检测结果/照片说明的叙述句中，规则无法按行列抽，
    改用 LLM 从正文句子里提取。输出结构与 _build_disease_rows 一致。
    正文无病害时合法返回 []；只有 API/解析失败才记 errors。
    """
    body = "\n".join(
        b.get("text", "") for b in report.get("blocks", [])
        if b.get("type") == "text"
    )[:6000]   # 这类报告正文总量不大，6000 字足够覆盖检测结果+处理意见
    if not body:
        return []
    try:
        result = extract_json(call_llm(
            prompts.NARRATIVE_DISEASE_PROMPT.format(body_text=body),
            json_mode=True))
        items = result.get("diseases", []) if isinstance(result, dict) else []
    except LLMTerminalError:
        raise
    except Exception as e:
        print(f"[extractor] 叙述性病害抽取 LLM 调用失败：{e}")
        if errors is not None:
            errors.append(f"叙述病害:{e}")
        return []

    rows = []
    for i, it in enumerate(items, 1):
        if not isinstance(it, dict):
            continue
        part = _normalize_part(str(it.get("病害部位", "")))
        dtype = _normalize_dtype(str(it.get("病害类型", "")))
        desc = str(it.get("病害描述", "")).strip()
        # 三要素里类型和描述必须有（部位偶有缺失时放占位"/"，与老报告空列同口径）
        if not dtype or not desc:
            continue
        rows.append({
            "序号": str(i),
            "病害部位": part or "/",
            "病害类型": dtype,
            "病害描述": desc,
        })
    return rows


def _compose_detail_conclusion(report: dict, brief: dict) -> str:
    """拼"详细结论"正文：评分概述 + 病害概括（保底版本，不依赖 LLM）。"""
    s = report["scores"]
    parts = []
    if s.get("总体评分"):
        sentence = f"经综合评定，该桥总体技术状况评分 {s['总体评分']} 分"
        if s.get("总体等级"):
            sentence += f"，总体技术状况等级为 {s['总体等级']}"
        parts.append(sentence + "。")
    components = []
    for name in ("上部结构", "下部结构", "桥面系"):
        score, grade = s.get(name + "评分"), s.get(name + "等级")
        if score:
            text = f"{name}评分 {score} 分"
            if grade:
                text += f"（{grade}）"
            components.append(text)
    if components:
        parts.append("其中，" + "，".join(components) + "。")
    prev = report["previous"]
    if not prev["has_compare"]:
        parts.append("本报告未提供可用的往年检测评分及病害对比数据。")
    return "\n".join(parts)


# ------------------------------------------------------------
# 大模型部分
# ------------------------------------------------------------
def _sanitize_compare_item(item: dict) -> dict:
    """把 LLM 返回的一条三列结果清洗成官方枚举口径。"""
    # 是否新增：只有"是"才算新增，其余写法（包括空）一律按"否"
    is_new = "是" if str(item.get("是否新增", "")).strip() == "是" else "否"
    # 上一次定检状态：三态归一
    pv = str(item.get("上一次定检状态", "")).strip()
    pvn = re.sub(r"\s+", "", pv)
    if "未发现" in pvn:
        prev_state = "上一次定检未发现"
    elif "已发现" in pvn:
        prev_state = pv if pv.startswith("上一次定检已发现") else "上一次定检已发现" + pvn
    elif pvn in ("", "无", "/", "否"):
        # 模型没给状态：与"是否新增"保持自洽（标签口径：未发现↔新增=是）
        prev_state = "上一次定检未发现" if is_new == "是" else "无"
    else:
        prev_state = "上一次定检已发现" + pvn
    # 发展程度：空/无发展类 → "无"
    dv = str(item.get("发展程度", "")).strip()
    if not dv or dv in ("无", "否", "/", "稳定", "无发展", "未见明显发展", "无明显变化"):
        dev = "无"
    else:
        dev = dv
    return {"是否新增": is_new, "上一次定检状态": prev_state, "发展程度": dev}


def _llm_compare_diseases(report: dict, diseases: list, errors: list = None,
                          skip_indexes: set = None) -> dict:
    """
    调 LLM 判断每条病害的 是否新增/上次状态/发展程度。返回 {完整列表序号: {...}}。
    skip_indexes：已被形态A规则锁定的行序号（1 起），不喂给 LLM、不花额度。
    病害多时按 50 条/批分批调用（大佛寺等大桥动辄 400+ 行，单次塞不下）。
    """
    prev = report["previous"]
    # 无对比年度或没有任何对比原文：无法判断，返回空（上层填默认值）
    if not prev.get("has_compare") or not prev.get("prev_text"):
        return {}

    skip_indexes = skip_indexes or set()
    # 用"完整列表序号"编号，保证多批返回能合并回原行
    indexed = [(i, d) for i, d in enumerate(diseases, 1) if i not in skip_indexes]
    if not indexed:
        return {}

    BATCH = 50
    merged = {}
    any_fail = False
    for start in range(0, len(indexed), BATCH):
        batch = indexed[start:start + BATCH]
        lines = [f"{i}. [{d['病害部位']}] {d['病害类型']}：{d['病害描述']}"
                 for i, d in batch]
        prompt = prompts.DISEASE_COMPARE_PROMPT.format(
            current_diseases="\n".join(lines),
            previous_text=prev["prev_text"][:3000],
        )
        try:
            result = extract_json(call_llm(prompt, json_mode=True))
            if not isinstance(result, list):
                raise ValueError("病害对比结果必须为数组")
            expected = {i for i, _ in batch}
            batch_result = {}
            for item in result:
                if not isinstance(item, dict):
                    raise ValueError("病害对比记录必须为对象")
                idx = int(item["index"])
                if idx not in expected or idx in batch_result:
                    raise ValueError(f"病害对比索引越界或重复：{idx}")
                if item.get("是否新增") not in ("是", "否"):
                    raise ValueError(f"病害对比是否新增无效：{idx}")
                for field in ("上一次定检状态", "发展程度"):
                    if not isinstance(item.get(field), str) or not item[field].strip():
                        raise ValueError(f"病害对比缺少{field}：{idx}")
                batch_result[idx] = _sanitize_compare_item(item)
            if set(batch_result) != expected:
                raise ValueError("病害对比未完整覆盖本批索引")
            merged.update(batch_result)
        except LLMTerminalError:
            raise
        except Exception as e:
            any_fail = True
            print(f"[extractor] 病害对比 LLM 第{start // BATCH + 1}批调用失败，该批降级默认值：{e}")
            if errors is not None:
                errors.append(f"病害对比批{start // BATCH + 1}:{e}")
    return merged


def _llm_conclusion(report: dict, diseases: list, errors: list = None) -> dict:
    """调 LLM 生成 总体结论/主要风险点/建议概述。"""
    s = report["scores"]
    scores_text = "；".join(f"{k}={v}" for k, v in s.items() if v)
    diseases_text = "\n".join(f"[{d['病害部位']}] {d['病害类型']}：{d['病害描述']}"
                              for d in diseases[:50])
    prompt = prompts.CONCLUSION_PROMPT.format(
        bridge_name=report["bridge_name"],
        report_date=report["report_date"],
        scores_text=scores_text,
        previous_text=report["previous"]["prev_text"][:1500] or "无对比数据",
        diseases_text=diseases_text,
    )
    try:
        result = extract_json(call_llm(prompt, json_mode=True))
        if not isinstance(result, dict):
            raise ValueError("结论结果必须为对象")
        for field in ("总体结论", "主要风险点", "病害发展趋势与具体说明"):
            if not isinstance(result.get(field), str) or not result[field].strip():
                raise ValueError(f"结论缺少有效字段：{field}")
        return result
    except LLMTerminalError:
        raise
    except Exception as e:
        print(f"[extractor] 结论生成 LLM 调用失败：{e}")
        if errors is not None:
            errors.append(f"结论生成:{e}")
    return {}


def _llm_advice(report: dict, diseases: list, errors: list = None) -> dict:
    """调 LLM 生成 建议明细/病害成因/处置建议/安全影响。"""
    diseases_text = "\n".join(f"[{d['病害部位']}] {d['病害类型']}：{d['病害描述']}"
                              for d in diseases[:50])
    # 从原文里找"建议/处理措施"章节的文字作为参考
    advice_text = _find_advice_text(report)
    prompt = prompts.ADVICE_PROMPT.format(
        diseases_text=diseases_text,
        advice_text=advice_text[:3000],
    )
    try:
        result = extract_json(call_llm(prompt, json_mode=True))
        if not isinstance(result, dict) or not isinstance(result.get("建议明细"), list):
            raise ValueError("建议结果必须包含建议明细数组")
        for item in result["建议明细"]:
            if not isinstance(item, dict) or any(
                not isinstance(item.get(field), str) or not item[field].strip()
                for field in ("建议类别", "建议内容", "病害部位")
            ):
                raise ValueError("建议明细记录缺少有效字段")
        for field in ("病害成因", "处置建议", "安全影响"):
            if not isinstance(result.get(field), str) or not result[field].strip():
                raise ValueError(f"建议结果缺少有效正文：{field}")
        return result
    except LLMTerminalError:
        raise
    except Exception as e:
        print(f"[extractor] 建议生成 LLM 调用失败：{e}")
        if errors is not None:
            errors.append(f"建议生成:{e}")
    return {}


def _find_advice_text(report: dict) -> str:
    """
    在报告正文里找"建议/处理措施/处治"相关章节的文字。

    之前版本的坑（导致建议召回 0%）：
      1. 目录行 "12 处理建议 49"（末尾带页码）也被当成章节标题触发收集，
         把后面 20 段目录/前言/概述全收了；等真正正文建议章节出现时，
         早已收满 20 段 break 了，真正的建议文字反而错过。
      2. 关键词里没列"处理建议/养护建议/处治建议/对策"，很多报告触发不到。
      3. 遇到下一个编号小节就立刻 break，但正文里的"建议"章节编号常被
         "目录项"提前消费过——太急 break 会漏掉真建议。

    修复思路（按优先级）：
      a) 过滤目录行：形如 "12 处理建议 49"（末尾跟数字页码）不算章节触发；
      b) 章节关键词扩全；
      c) 不是"遇到下一个编号就停"，而是"遇到【新的、非建议类编号小节】才停"；
      d) 完全没找到章节时，兜底收集所有含"建议""处治""修补"关键词的正文段落。
    """
    text_blocks = [b["text"] for b in report["blocks"] if b["type"] == "text"]

    # ---- 章节标题关键词（按"最可能是真标题"的强度排列）----
    # 这些词只要出现在较短的一行里，就算是章节标题候选
    SECTION_KW = re.compile(
        r"(处理建议|处治建议|处置建议|养护建议|维修建议|"
        r"处治方案|处置措施|处理措施|维修对策|建议措施)")

    def _is_toc_line(t: str) -> bool:
        """判断是不是目录行（典型特征：末尾带页码数字，且整行较短）。"""
        # 行尾是一串数字（页码），而且这串数字前面有空格或制表符
        if re.search(r"[\s\.·\-]{2,}\d{1,3}\s*$", t):
            return True
        # "12 处理建议 49" 这种：行尾是 1~3 位数字，且数字前的词里含"建议"
        if re.match(r"^\s*\d+[\.\s、]*[^0-9]{2,15}\s+\d{1,3}\s*$", t):
            return True
        return False

    def _is_section_title(t: str) -> bool:
        """判断是不是"建议/处理措施"相关章节的标题。
        必须同时满足：长度短 + 不是目录行 + 含关键词 + 像个标题（带编号/以关键词结尾）。"""
        if len(t) > 50:
            return False
        if _is_toc_line(t):
            return False
        if not SECTION_KW.search(t):
            return False
        # 必须像个"章节标题"，否则正文里"给出养护建议值""提出维修建议"
        # 这种半句话会误触发：
        #   a) 开头带章节编号：12、6.3、十二、第6章 等
        if re.match(r"^\s*(?:第?\d+[\.\s、章节篇部分]|\d+(?:\.\d+)*[\s、.．]|[一二三四五六七八九十]+[、.]\s*)", t):
            return True
        #   b) 行尾就是关键词（"12 处理建议"、"处理建议"这种）
        if re.search(r"(处理建议|处治建议|处置建议|养护建议|维修建议|"
                     r"处治方案|处置措施|处理措施|维修对策|建议措施)\s*$", t):
            return True
        return False

    def _is_next_section(t: str) -> bool:
        """判断是不是【另一个编号小节的标题】（用于停止收集）。
        注意：如果标题本身还是"建议/措施"类，就不停（防止被同类子标题打断）。

        关键修复（建议召回偏低的主因之一）：报告的建议章节几乎都是
        "1、… 2、… 3、…"的【列表】形式，阿拉伯数字+顿号的行是列表项，
        而不是新小节标题。旧逻辑把"1、…"当成新小节标题，导致只收集到
        第一条建议就停止（实测 34-新华立交 标签 8 条建议只提取到 2 条，
        2016 大佛寺 8 条只提取到前几条）。这里改为：只有多级编号
        （6.3 / 6.3.2）、"第X章/节"、或很短的中文数字标题才算新小节；
        纯"数字+顿号"一律当建议列表项，继续收集。"""
        if len(t) > 40:
            return False
        if SECTION_KW.search(t):     # 还是建议/措施类标题 → 不停止
            return False
        # 多级编号：6.3 / 6.3.2 xxx → 新小节
        if re.match(r"^\s*\d+\.\d+", t):
            return True
        # "第X章/节/部分" → 新小节
        if re.match(r"^\s*第[一二三四五六七八九十百\d]+[章节篇部分]", t):
            return True
        # 中文数字编号（一、二、）且很短 → 可能是新小节
        if re.match(r"^\s*[一二三四五六七八九十]+[、.]\s*", t) and len(t) < 15:
            return True
        # 纯"1、…""2、…" → 视为建议列表项，继续收集
        return False

    # ---- 扫描正文，收所有"建议章节"的段落（支持多段章节）----
    collected = []
    collecting = False
    section_paras = []
    for t in text_blocks:
        if _is_section_title(t):
            # 开始新一段章节收集
            if section_paras:
                collected.extend(section_paras)
            collecting = True
            section_paras = []
            continue
        if collecting:
            if _is_next_section(t):
                # 遇到下一个非建议类编号小节 → 结束本段
                collected.extend(section_paras)
                section_paras = []
                collecting = False
                continue
            section_paras.append(t)
            # 单段建议章节最多 30 段
            if len(section_paras) >= 30:
                collected.extend(section_paras)
                section_paras = []
                collecting = False
    if section_paras:
        collected.extend(section_paras)

    text = "\n".join(collected).strip()

    # ---- 兜底：如果上面完全没抓到，或抓到的内容太少（<200字符），
    #      就全表里找含"建议/处治/修补"的段落 ----
    #      典型场景：人行天桥报告的"处理建议"标题后直接是附录，
    #      真正的建议内容在标题之前的段落里（解析顺序问题）。
    if len(text) < 200:
        KW = re.compile(
            r"(建议|处治|处置|修补|维修|养护|处理|"
            r"修复|除锈|回填|修理|增设|清除|涂刷|勾缝|"
            r"补强|加固|更换|重做|整治|灌注|粘贴|涂装)")
        fallback = []
        for t in text_blocks:
            # 排除目录行、排除太短/太长的行
            if KW.search(t) and 10 < len(t) < 400 and not _is_toc_line(t):
                fallback.append(t)
            if len(fallback) >= 30:
                break
        if len("\n".join(fallback).strip()) > len(text):
            text = "\n".join(fallback)

    return text[:5000]   # 多给一点，够 LLM 看


# ------------------------------------------------------------
# 后处理归一化
# ------------------------------------------------------------
def _normalize_part(part: str) -> str:
    """部位名称归一：去空白、去多余换行。"""
    return re.sub(r"\s+", "", part or "")


def _normalize_dtype(dtype: str) -> str:
    """病害类型归一：同义词合并（查 config 里的映射表）。"""
    dtype = re.sub(r"\s+", "", dtype or "")
    return DISEASE_SYNONYM_MAP.get(dtype, dtype)


def _normalize_diseases(diseases: list) -> list:
    """病害列表整体后处理：描述符号归一、去重、空值过滤。"""
    from code.extractor.advice_postprocess import normalize_dimension_symbols
    seen = set()
    result = []
    for d in diseases:
        d["病害描述"] = normalize_dimension_symbols(d["病害描述"])
        key = (d["病害部位"], d["病害类型"], d["病害描述"])
        if key in seen or not d["病害描述"]:
            continue
        seen.add(key)
        result.append(d)
    return result


def _build_advice_summary(suggestions: list) -> str:
    """
    从建议明细自动统计"建议概述"字符串。
    格式："N条立即处置、N条尽快维修、N条预防性养护"
    这样可以保证建议概述和建议明细的数字完全一致，
    避免 LLM 两边各说各话导致概述得分低。
    """
    counts = {"立即处置": 0, "尽快维修": 0, "预防性养护": 0}
    for s in suggestions:
        cat = s.get("建议类别", "")
        if cat in counts:
            counts[cat] += 1
    return f"{counts['立即处置']}条立即处置、{counts['尽快维修']}条尽快维修、{counts['预防性养护']}条预防性养护"


def _normalize_suggestions(suggestions: list) -> list:
    """建议明细后处理：非处置条目过滤 + 去重 + 类别枚举校验 + 重新编号。

    【初赛遗留 P0 方案A，零 token】初赛建议 F1 未达标的根因是多报 73 条，
    其中大量是 LLM 把检测目的/方法陈述当成建议输出（初赛验证集实测）：
    以"通过桥梁荷载试验""通过桥梁质量检查""配筋混凝土桥梁正常使用极限状态"
    "分析桥梁结构动力特性"开头的不是处置建议，官方建议明细里没有这类条目。
    另外同一份报告内建议内容完全相同的只保留第一条（LLM 重复输出）。
    """
    NON_ADVICE_PREFIXES = (
        "通过桥梁荷载试验", "通过桥梁质量检查",
        "配筋混凝土桥梁正常使用极限状态", "分析桥梁结构动力特性",
    )

    def _is_real_advice(s: dict) -> bool:
        content = (s.get("建议内容") or "").strip()
        return bool(content) and not content.startswith(NON_ADVICE_PREFIXES)

    seen_content = set()
    result = []
    for s in suggestions:
        # —— 过滤非处置条目 + 内容级去重 ——
        if not _is_real_advice(s):
            continue
        content = (s.get("建议内容") or "").strip()
        if content in seen_content:
            continue
        seen_content.add(content)
        cat = s.get("建议类别", "")
        # 类别不在枚举里时，按关键词猜一个最接近的
        if cat not in SUGGESTION_CATEGORY_ENUM:
            if "立即" in cat:
                cat = "立即处置"
            elif "预防" in cat or "日常" in cat:
                cat = "预防性养护"
            else:
                cat = "尽快维修"
        # 【对齐官方标签分布】官方标签中 94% 的报告"立即处置"=0（全库 457 条建议里
        # 仅 5 条立即处置），而 LLM 倾向把严重病害（破损/露筋/锈蚀）的建议误判为
        # "立即处置"（实测预测 44 条 vs 标签 5 条），导致"建议"概述的三类计数与
        # 官方口径系统性偏移，摘要字段只得 0.5 分。这里做类别收敛：仅当建议内容
        # 明确含"立即/马上/紧急"这类紧急措辞时才保留"立即处置"，否则归入"尽快维修"。
        # 实测该收敛使"建议"概述摘要得分 +8.86pp（52.5%→61.4%），且不损伤建议明细
        # F1（明细匹配不评类别）。
        if cat == "立即处置" and not re.search(r"立即|马上|紧急", s.get("建议内容", "")):
            cat = "尽快维修"
        from code.extractor.advice_postprocess import split_maintenance_text
        pieces = split_maintenance_text(content) if cat == "预防性养护" else [content]
        for piece in pieces:
            if piece != content and piece in seen_content:
                continue
            seen_content.add(piece)
            result.append({
                "序号": str(len(result) + 1),
                "建议类别": cat,
                "建议内容": piece,
                "病害部位": s.get("病害部位", ""),
            })
    return result

# ------------------------------------------------------------
# 字段级刷新用的包装函数
# ------------------------------------------------------------
def gen_conclusion(report: dict, diseases: list, errors: list = None) -> str:
    """刷新用：只生成总体结论文本。"""
    result = _llm_conclusion(report, diseases, errors)
    return result.get("总体结论", "")


def gen_trend(report: dict, diseases: list, errors: list = None) -> str:
    """刷新用：只生成病害发展趋势文本。"""
    result = _llm_conclusion(report, diseases, errors)
    return result.get("病害发展趋势与具体说明", "")


def gen_risk_point(report: dict, diseases: list, errors: list = None) -> str:
    """刷新用：只生成主要风险点文本。"""
    result = _llm_conclusion(report, diseases, errors)
    return result.get("主要风险点", "")


