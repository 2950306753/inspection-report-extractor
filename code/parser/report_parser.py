# -*- coding: utf-8 -*-
"""
报告语义解析器
================
在 docx_parser（只负责"读字"）之上，再加一层"看懂报告"的能力：
  ① 从全文找出桥梁名称、报告日期；
  ② 从众多表格中认出"病害表 / 评分汇总表 / 上年对比表"分别是谁；
  ③ 从评分表和正文里抠出 总体/上部结构/下部结构/桥面系 的分数与等级；
  ④ 把散落在多张病害表里的病害行，汇总成一份统一格式的病害清单。

这一层全部是"规则解析"（不用大模型），优点是：稳定、零成本、
结果可复现——表格里写的是什么就抽什么，绝不掺水。
"""

import os
import re

from code.parser.docx_parser import parse_docx


# ============================================================
# 1. 表格分类：认出每张表是干什么的
# ============================================================
def classify_tables(parsed: dict) -> dict:
    """
    按表头特征把报告里的表格分成几类。

    返回：
        {
          "disease":  [表信息...],   # 病害表（表头含 病害位置/病害类型 之类）
          "bci_summary": [表信息...],# 全桥技术状况汇总表（含 部位名称/技术状况指数/BCI）
          "compare":  [表信息...],   # 与上一次检测的对比表（含 上一次检测结果/本次检测结果）
          "other":    [表信息...],   # 其余表格（仪器表、委托信息表等，不用管）
        }
    """
    result = {"disease": [], "bci_summary": [], "compare": [], "other": []}
    for table in parsed["tables"]:
        header_text = "".join(table["header"])
        # 表头关键词匹配专用串：去掉所有空白。
        # 有些机构的表头喜欢在字里夹空格（"位 置""病 害 情 况"），
        # 不处理的话"位置" in "位 置" 永远是 False，整张病害表会被漏认。
        header_norm = re.sub(r"\s+", "", header_text)
        header_cells_norm = [re.sub(r"\s+", "", h) for h in table["header"]]

        # —— 病害表识别（放宽，兼容更多变体）——
        # 识别信号：
        #   a) 出现"病害种类/病害类型/损坏类型/缺损情况"（核心病害词）
        #   b) 同时出现"位置/部位/构件名称/构件"（定位词）
        # 排除信号：如果表头含"扣分值/评分/BCIm/BCIk"，说明是 BCI 扣分明细表
        #           （这种表也有"部位+损坏类型"，但它不是病害清单表）
        has_disease_kw = any(k in header_norm for k in
                             ["病害种类", "病害类型", "损坏类型", "缺损类型",
                              "缺损情况", "病害描述", "损坏描述", "病害情况",
                              "缺损描述", "检查结果"])
        has_loc_kw = any(k in header_norm for k in
                         ["位置", "部位", "构件名称", "构件"])
        # 排除信号：如果表头含"扣分值/评分/BCIm/BCIk/BCIλ/BCIx"等，说明是 BCI 扣分明细表
        #           （这种表也有"部位+损坏类型"，但它不是病害清单表）
        #           注意希腊字母 λ(Lambda) 在报告里大小写/半角全角混用，全部列出
        is_score_table = any(k in header_norm for k in
                             ["扣分值", "Dpij", "Wij", "MDPi", "BCIm",
                              "BCIk", "BCIx", "SDPkl", "Wkl",
                              "BCIλ", "BCIΛ", "BCIλly", "BCIΛly",
                              "IDPλl", "IDPΛl", "Wλl", "WΛl",
                              "DPλly", "DPΛly", "Wλly", "WΛly"])
        if has_disease_kw and has_loc_kw and not is_score_table:
            # —— 进一步排除"整体状态表"（假病害表）——
            # 有些报告有一类表：表头写着"位置 | 病害种类 | 具体位置"，
            # 但第二列"病害种类"的值是「整体良好/一般/较差」这种状态评级，
            # 不是真正的病害类型；第三列描述也经常对应不上（写着别的部位病害）。
            # 这种表不是逐条病害清单，不能算病害表。
            # 判断方法：找"病害种类/类型"那一列，看看前 15 行里状态词占比是不是高。
            is_status_table = False
            # 先找病害类型列的下标（在去空格表头上找，兼容夹空格写法）
            type_col = -1
            for ci, h in enumerate(header_cells_norm):
                if any(k in h for k in ["病害种类", "病害类型", "损坏类型", "缺损类型"]):
                    type_col = ci
                    break
            if type_col >= 0 and table["rows"]:
                status_kw = ("良好", "一般", "较差", "差", "较好", "合格",
                             "整体良好", "整体一般", "整体较差")
                status_cnt = 0
                sample_rows = min(15, len(table["rows"]))
                for i in range(sample_rows):
                    cell = table["rows"][i][type_col] if type_col < len(table["rows"][i]) else ""
                    if any(k == cell.strip() for k in status_kw):
                        status_cnt += 1
                # 超过一半是状态词 → 这是整体状态表，不是病害清单
                if sample_rows >= 2 and status_cnt / sample_rows >= 0.5:
                    is_status_table = True
            if not is_status_table:
                result["disease"].append(table)
        # —— 全桥评分汇总表：表头含 "技术状况指数" 或整行含 "BCI" 和 "等级" ——
        elif "技术状况指数" in header_text and ("BCI" in header_text or "等级" in header_text):
            result["bci_summary"].append(table)
        # —— 对比表：表头同时含 "上一次" 和 "本次" ——
        elif "上一次" in header_text and "本次" in header_text:
            result["compare"].append(table)
        else:
            result["other"].append(table)
    return result


# ============================================================
# 2. 病害行抽取：把多张病害表合并成统一清单
# ============================================================
def _part_lib_match(cur: str, lib_part: str) -> bool:
    """
    跨表取证时的"同一部位"判断：
      ① 完全相同/互相包含（"下游侧栅栏"=="下游侧栅栏"）；
      ② 编号相交即算同部位："07-08#横隔板" ↔ "07#横隔板"/"08#横隔板"，
         把"A-B#"区间展开为一串编号后求交集。
    """
    c, l = (cur or "").strip(), (lib_part or "").strip()
    if not c or not l:
        return False
    if c == l or c in l or l in c:
        return True

    def _tokens(s):
        toks = set(re.findall(r"\d{1,3}#", s))
        m = re.search(r"(\d{1,3})\s*[-－—~～]\s*(\d{1,3})\s*#", s)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a <= b:
                toks.update(f"{n}#" for n in range(a, b + 1))
        return toks

    ct, lt = _tokens(c), _tokens(l)
    return bool(ct and lt and ct & lt)


def _disease_words(text: str) -> set:
    """从一句话里抽出所有命中的病害标准词（含别名）。"""
    t = text or ""
    words = set()
    for std, kws in _DTYPE_KEYWORDS:
        if std in t or any(k in t for k in kws):
            words.add(std)
    return words


def _match_prev_lib(part: str, dtype: str, desc: str, prev_lib: list):
    """
    在跨表"上次病害库"里找同一部位同一类病害的记录。
    命中返回该条历史原文（表示上次已发现），找不到返回 ""。
    要求：部位匹配 且 病害词匹配；当前行无任何病害词时只看部位（极少见）。
    """
    cur_words = _disease_words(f"{dtype}。{desc}")
    for lp, lv in prev_lib:
        if not _part_lib_match(part, lp):
            continue
        if not cur_words or (cur_words & _disease_words(lv)):
            return lv
    return ""


def _prev_cell_has_content(pc) -> bool:
    """历史列单元格是否有实质内容（None=本表无历史列；''/'/'=有列但无记录）。"""
    if pc is None:
        return False
    s = str(pc).strip()
    if not s or s in ("/", "∕", "／", "-", "—", "无"):
        return False
    return not re.fullmatch(r"[/∕／\-—~～\s]+", s)


def extract_disease_rows(parsed: dict) -> list:
    """
    从所有病害表中抽出病害行，统一成 5 列格式：
        [序号, 病害部位, 病害类型, 病害描述, 照片编号]

    列索引采用"先按关键词、再启发式兜底"策略，兼容各种表头：
      ① 部位列：病害位置/病害部位/部位/位置/构件名称/构件
      ② 类型列：病害类型/损坏类型/病害种类/类型
      ③ 描述列：
         - 优先匹配关键词：病害描述/损坏描述/病害情况/缺损描述/描述/具体位置/检查结果
         - 若多个"检查结果"列（如2013年7月、2013年9月），取【最右】的（通常是最新/本次结果）
         - 若都没有，取"病害类型列右边第一个非数值列"作为描述列
      ④ 序号/照片按关键词匹配
    """
    disease_tables = classify_tables(parsed)["disease"]
    all_rows = []

    # —— 跨表"上次病害库"（形态A增强）——
    # 同一报告的病害按部位分了很多张表（桥面系/上部/下部/塔柱…），同一种病
    # 在上次检查时可能记录在【另一张表】里。把各表"次新时期列"（如2013年7月）
    # 的非空记录汇总成 (部位, 原文) 库；本表历史列为空时再跨表取证。
    prev_lib = []

    def _period_of(h: str):
        if "本次" in h:
            return (9999, 12)
        my = re.search(r"(20\d{2})\s*年", h)
        if not my:
            return None
        mm = re.search(r"(\d{1,2})\s*月", h)
        return (int(my.group(1)), int(mm.group(1)) if mm else 6)

    for _t in disease_tables:
        _hn = [re.sub(r"\s+", "", h) for h in _t["header"]]
        _periods = {}
        for _ci, _h in enumerate(_hn):
            if any(k in _h for k in ("结果", "检查", "检测", "定检")):
                _ym = _period_of(_h)
                if _ym is not None:
                    _periods[_ci] = _ym
        if len(_periods) >= 2:
            _prev_ci = sorted(_periods.items(), key=lambda kv: kv[1])[-2][0]
            _part_ci = next((i for i, x in enumerate(_hn)
                             if any(k in x for k in
                                    ("病害位置", "病害部位", "部位", "位置", "构件名称", "构件"))), 0)
            for _r in _t["rows"]:
                if _prev_ci < len(_r):
                    _v = _r[_prev_ci].strip()
                    _p = _r[_part_ci].strip() if _part_ci < len(_r) else ""
                    if _v and _v not in ("/", "∕", "／"):
                        prev_lib.append((_p, _v))

    for table in disease_tables:
        header = table["header"]
        ncol = len(header)
        # 去空格表头：兼容"位 置""病 害 情 况"这种字间夹空格的写法
        header_norm = [re.sub(r"\s+", "", h) for h in header]

        # —— 先按关键词找各列（在去空格表头上匹配）——
        def find_col(candidates):
            for ci, h in enumerate(header_norm):
                for kw in candidates:
                    if kw in h:
                        return ci
            return -1

        seq_idx   = find_col(["序号", "编号"])
        part_idx  = find_col(["病害位置", "病害部位", "部位", "位置",
                              "构件名称", "构件"])
        dtype_idx = find_col(["病害类型", "损坏类型", "病害种类", "缺损类型", "类型"])
        photo_idx = find_col(["照片编号", "照片", "图片编号", "图片", "图号"])

        # 描述列：候选有多个（大佛寺同时有"7月结果"和"9月结果"），取最右的
        desc_candidates_kw = ["病害描述", "损坏描述", "病害情况", "缺损描述",
                              "缺损情况", "描述", "具体位置", "检查结果"]
        desc_idxs = [ci for ci, h in enumerate(header_norm)
                     if any(kw in h for kw in desc_candidates_kw)]
        # 过滤掉序号/照片列（避免描述列误选到照片）
        desc_idxs = [ci for ci in desc_idxs
                     if ci != photo_idx and ci != seq_idx]
        desc_idx = max(desc_idxs) if desc_idxs else -1

        # —— 描述列启发式兜底：如果上面都没找到，就用"病害类型列右边第一个非数值列" ——
        if desc_idx < 0 and dtype_idx >= 0:
            for ci in range(dtype_idx + 1, ncol):
                h = header_norm[ci]
                # 跳过明显的数值列（长度/宽度/扣分值）
                if any(skip in h for skip in ["长度", "宽度", "扣分", "平均值",
                                              "最小值", "标准差", "深度", "强度"]):
                    continue
                # 跳过照片列
                if ci == photo_idx:
                    continue
                desc_idx = ci
                break

        # —— 部位列兜底：若没找到部位列，取第一列（老报告"位置"就是第一列）——
        if part_idx < 0:
            part_idx = 0 if 0 != dtype_idx else 1

        # —— 跨期历史列识别（形态A）——
        # 同一张病害表并列多个时期的检查结果列时（如
        # "构件名称|病害种类|2013年7月检查结果|2013年9月检查结果"），
        # 最新时期列是本次（通常就是上面取到的最右描述列），次新列是"上一次"。
        # 把上次列下标找出来，逐行带出其原文，供上层直接判定三列。
        def _period_of(h: str):
            """从表头解析检查时期 (年,月)；'本次'列视为最新；非时期列返回 None。"""
            if "本次" in h:
                return (9999, 12)
            my = re.search(r"(20\d{2})\s*年", h)
            if not my:
                return None
            mm = re.search(r"(\d{1,2})\s*月", h)   # 兼容"2013年检查7月结果"这种月在年后的写法
            return (int(my.group(1)), int(mm.group(1)) if mm else 6)

        period_cols = {}
        for ci, h in enumerate(header_norm):
            if any(k in h for k in ("结果", "检查", "检测", "定检")):
                ym = _period_of(h)
                if ym is not None:
                    period_cols[ci] = ym
        prev_col_idx = -1
        if len(period_cols) >= 2:
            ordered = sorted(period_cols.items(), key=lambda kv: kv[1])
            prev_col_idx = ordered[-2][0]    # 次新时期列 = 上一次

        col_map = {
            "seq": seq_idx, "part": part_idx, "dtype": dtype_idx,
            "desc": desc_idx, "photo": photo_idx, "prev": prev_col_idx,
        }

        for row in table["rows"]:
            def get(key):
                idx = col_map[key]
                return row[idx] if 0 <= idx < len(row) else ""

            desc = get("desc").strip()
            dtype = get("dtype").strip()
            part = get("part").strip()
            seq = get("seq").strip()

            # —— 过滤 1：重复表头行（跨页续表的"序号|病害位置|…"这种）——
            # 判定依据：首列是"序号/编号/位置"等表头字样，或该行全部关键词都是表头词
            # 注意：续表表头也可能夹空格（"位 置"），比较前先去空白
            part_nospace = re.sub(r"\s+", "", part)
            dtype_nospace = re.sub(r"\s+", "", dtype)
            if part_nospace in ("位置", "病害位置", "病害部位", "部位", "构件名称", "构件",
                                "序号", "编号") or \
               dtype_nospace in ("病害类型", "损坏类型", "病害种类", "类型"):
                continue

            # —— 过滤 2：照片说明/示意图行，不是病害 ——
            # 例如 "1）缺陷照片"、"2）病害分布示意图（单位：m）"、"2.4.4  附属设施"这种
            whole_line = "".join(row).strip()
            if re.match(r"^\s*\d+[）)]", whole_line) and (
                "照片" in whole_line or "示意图" in whole_line or "分布" in whole_line):
                continue
            # 只有一行只有照片号、没有文字说明的行（整行以"照"开头）
            if re.match(r"^照[\.\-0-9a-zA-Z]+", desc) and len(desc) < 30:
                continue

            # —— 过滤 3：描述为空或只有标点/空值符号 ——
            if not desc or re.fullmatch(r"[/∕／\-—~～。、\s]+", desc):
                continue

            # —— 过滤 4：类型为"/"或空，且描述说明"无病害/良好/已处治"的行 ——
            # 这些是"确认该处无问题"的记录，不属于病害
            NO_DISEASE_PAT = re.compile(
                r"(未见明显病害|未见明显缺陷|状况良好|整体良好|整体状况良好|无明显病害|"
                r"^良好$|^无$|未见异常|未见病害|已处治|已修复|病害已处治|未发现明显|未发现病害)")
            dtype_empty = (not dtype) or dtype in ("/", "∕", "／", "无", "良好")
            if dtype_empty and NO_DISEASE_PAT.search(desc):
                continue
            # —— 过滤 4b：描述明确表示"外观良好/未见异常/完好"的行 ——
            # 无论类型是什么，这些都是"确认该处无问题"的记录
            NORMAL_STATUS_PAT = re.compile(r"(外观良好|未见异常|未见明显异常|状况完好|完好无损)")
            if NORMAL_STATUS_PAT.search(desc):
                continue
            # 形态A历史列判定（实测标签口径，严格区分两种表）：
            #  ① 本表就是"双时期表"（含7月/9月两列）→ 以本行7月格为唯一权威：
            #     有内容=已发现；"/"=未发现。绝不跨表翻案（同部件不同位置的
            #     个体病害在别的表有记录，也不能算本条已存在，否则大面积误判）。
            #  ② 本表是"单时期表"（只有本次9月列）→ 才允许查全报告跨表库：
            #     同部位同类型在7月库有记录=已发现，否则=未发现。
            prev_cell = None
            if prev_col_idx >= 0:
                prev_cell = row[prev_col_idx].strip() if prev_col_idx < len(row) else ""
            elif prev_lib:
                hit_text = _match_prev_lib(part, dtype, desc, prev_lib)
                prev_cell = hit_text if hit_text else ""
            all_rows.append({
                "seq": get("seq"),
                "part": part,
                "dtype": dtype,
                "desc": desc,
                "photo": get("photo"),
                "section": table["section"],
                "_prev_cell": prev_cell,
            })
    # —— 过滤 5：类型回填 + 噪声剔除 ——
    # 有些报告的病害表类型列空着（或写 "/"），病害信息全挤在描述列里；
    # 还有的行压根不是病害（"桥面未设置管养标识牌""泄水孔现状"）。
    # 处理策略：
    #   a) 类型为空 / "/" / "无" → 从描述里抽关键词回填
    #   b) 描述里一个病害关键词都找不到 → 整行丢掉（标签里也没有这种行）
    all_rows = _finalize_disease_rows(all_rows)
    return all_rows


# ============================================================
# 2.1 病害类型回填 + 噪声过滤
# ============================================================
# 【关键词 → 标准类型名】映射表（按标签里的真实命名来，保证和官方对齐）
# 注意顺序：长词优先匹配，比如"渗水泛碱"要比"渗水"先匹配到。
_DTYPE_KEYWORDS = [
    # 复合类型（标签里常见的组合，最长的放前面）
    ("渗水泛碱", ["渗水泛碱", "渗水、泛碱", "渗水泛减"]),
    ("破损露筋", ["破损露筋", "破损、露筋", "露筋破损"]),
    ("蜂窝麻面", ["蜂窝麻面", "蜂窝、麻面"]),
    ("露筋锈蚀", ["露筋锈蚀", "露筋、锈蚀", "钢筋锈蚀露筋"]),
    ("剪切变形", ["剪切变形"]),
    ("纵向裂缝", ["纵向裂缝", "纵裂"]),
    ("横向裂缝", ["横向裂缝", "横裂"]),
    ("竖向裂缝", ["竖向裂缝", "竖裂"]),
    ("网状裂缝", ["网状裂缝", "网裂"]),
    ("斜向裂缝", ["斜向裂缝", "斜裂"]),
    ("涂层脱落", ["涂层脱落", "涂层剥落"]),
    ("积水", ["积水"]),
    ("堵塞", ["堵塞"]),
    ("缺失", ["缺失"]),
    ("变形", ["变形"]),
    ("开裂", ["开裂"]),
    ("剥落", ["剥落"]),
    ("脱落", ["脱落"]),
    ("锈蚀", ["锈蚀"]),
    ("泛碱", ["泛碱", "返碱"]),
    ("渗水", ["渗水", "渗漏水", "漏水", "渗漏"]),
    ("露筋", ["露筋", "钢筋外露"]),
    ("破损", ["破损", "损坏", "碎裂", "碎裂"]),
    ("裂缝", ["裂缝", "裂纹", "缝宽"]),
    ("划痕", ["划痕", "刮痕"]),
    ("磨损", ["磨损"]),
    ("坑槽", ["坑槽", "坑洞"]),
    ("不密实", ["不密实", "浇筑不实", "浇筑不密实"]),
    ("外鼓", ["外鼓", "鼓包"]),
    ("老化开裂", ["老化开裂", "老化"]),
    ("积土", ["积土", "堆积", "淤泥堆积"]),
    ("垃圾堆积", ["垃圾堆积", "杂物堆积"]),
    ("模板未拆", ["模板未拆", "模板未拆除"]),
    ("未设置", ["未设置"]),
    ("水渍", ["水渍"]),
    ("麻面", ["麻面"]),
    ("蜂窝", ["蜂窝"]),
    ("车辙", ["车辙"]),
    ("空洞", ["空洞"]),
]


def _is_status_word(s: str) -> bool:
    """
    判断字符串是不是"状态评级词"而不是病害类型。
    比如"整体良好""一般""较差"是状态，不是病害名。
    """
    STATUS_WORDS = {"良好", "整体良好", "一般", "较好", "较差", "差", "合格",
                    "正常", "完好", "正常状态", "状态良好", "基本完好",
                    # 阶段1补充：体检类报告常见的"没毛病"表述（只说状态、不指具体病害）
                    "未见明显缺陷", "未见明显病害发展", "未见明显病害",
                    "无明显病害", "无病害", "未见异常", "外观状况良好",
                    "外观良好", "外观状况较好", "情况良好", "状况良好"}
    return s.strip() in STATUS_WORDS


# 历史处置记录/修补痕迹相关词（仅用于辅助判断，当前规则已不依赖此表过滤原文行，
# 保留以备后续按报告年份等更细粒度策略使用）
_DISPOSE_KWS = ["修补痕迹", "修补后", "已处治", "处治后", "加固后",
                "碳纤维", "已处理", "处理后", "修复后", "粘贴钢板后", "补强后"]


def _finalize_disease_rows(rows: list) -> list:
    """
    病害行最终清洗：类型回填 + 噪声过滤。
    只改 dtype 为空/"/"/"无"的行，已经有类型的行原样保留。

    【阶段1 P0 关键策略】对"修补痕迹/碳纤维加固"行不能一刀切：
      - 80 份验证集实测：2016 年大佛寺等报告的标签会照单收录原表类型列写明的
        "修补/加固"行（27 条命中），而 2012 年大佛寺、上桥系列不收（22 条多报），
        肖家河桥连"类型列为空、描述只写 P3 修补痕迹"的行都收（7 条）——
        收不收完全取决于标注口径，报告内容无法区分。
      - 数据上最优口径：
        ① 原表类型列"白纸黑字"写了类型的行 → 一律保留（只除状态词行），
           尊重原报告编制方的认定，救回 27+2 条命中，代价仅 22 条多报，F1 更高；
        ② 类型列为空/"/"的行 → 只从描述回填"活病害关键词"。
           回填关键词表已不含"修补/修补痕迹/加固"（见 _DTYPE_KEYWORDS），
           所以空类型、描述只提修补痕迹的行自然被丢（23 条多报），
           而"裂缝修补处泛碱"会按泛碱/裂缝等活病害正常回填保留。
    """
    result = []
    for r in rows:
        dtype = (r.get("dtype") or "").strip()
        desc = (r.get("desc") or "").strip()

        # 类型不为空（且不是 "/" "无"）→ 原文行，原则上一律保留
        # 唯一例外：类型本身就是"良好/未见明显缺陷"这种状态评级词，不是病害
        if dtype and dtype not in ("/", "∕", "／", "无"):
            if _is_status_word(dtype):
                continue
            result.append(r)
            continue

        # 类型空/"/" → 从描述里抽关键词回填
        found_types = []
        for std_name, keywords in _DTYPE_KEYWORDS:
            # 已经匹配到的就跳过（去重）
            if std_name in found_types:
                continue
            for kw in keywords:
                if kw in desc:
                    found_types.append(std_name)
                    break   # 一个 std_name 命中一个 kw 就够了

        if found_types:
            # 描述里确实提到了病害 → 回填类型，保留
            r = dict(r)   # 复制一份，不污染原 dict
            r["dtype"] = "、".join(found_types)   # 多个用顿号拼，跟标签风格一致
            result.append(r)
        # 一个病害关键词都没找到 → 是噪声，丢掉
        # （比如"桥面未设置管养标识牌""外观状况较好""泄水孔现状"这种）
    return result


# ============================================================
# 3. 评分与等级抽取：先查汇总表，查不到再用正则扫正文
# ============================================================
def extract_scores(parsed: dict) -> dict:
    """
    抽出 8 个评分相关字段：
      总体评分/总体等级、上部结构评分/等级、下部结构评分/等级、桥面系评分/等级
    查不到的字段填空字符串 ""。
    """
    scores = {k: "" for k in [
        "总体评分", "总体等级", "上部结构评分", "上部结构等级",
        "下部结构评分", "下部结构等级", "桥面系评分", "桥面系等级"]}
    # AC等报告先展示历史汇总表；本次评分的表格与正文必须使用同一时间域。
    # 幅别锚点（"左幅桥…BCI=xx"）常位于历史对比叙述中，须从剥离前的全文取。
    anchor_text = "\n".join(b["text"] for b in parsed.get("blocks", [])
                            if b.get("type") == "text")
    parsed = _current_scoring_view(parsed)

    # —— 第一步：从 BCI 汇总表里找（最权威，直接读数）——
    for table in classify_tables(parsed)["bci_summary"]:
        header = table["header"]
        # 找"BCI 列"和"等级列"的下标（不同报告列名略有差异，用关键词模糊定位）
        bci_col = _find_col(header, ["BCI", "全桥", "总体", "整体技术状况指数"])
        grade_col = _find_col(header, ["等级"])
        for row in table["rows"]:
            row_text = "|".join(row)
            # 部位行：按部位名取该行分数和等级
            for part_key in ["上部结构", "下部结构", "桥面系"]:
                if part_key in row_text:
                    num = _first_number(row)
                    grade = _first_grade(row_text)
                    if num and not scores[f"{part_key}评分"]:
                        scores[f"{part_key}评分"] = num
                    if grade and not scores[f"{part_key}等级"]:
                        scores[f"{part_key}等级"] = grade
            # 总体评分/等级：BCI 列和等级列是整表共用的总值（每行都重复同一个数），
            # 任取一行读到即可。这就是之前"总体等级只有8%"的根源——
            # 总值不在单独"总体"行，而是作为一列藏在每个部位行里。
            if bci_col >= 0 and bci_col < len(row) and not scores["总体评分"]:
                v = row[bci_col].strip()
                m = re.fullmatch(r"(\d{1,3}(?:\.\d{1,2})?)", v)
                if m and 0 <= float(m.group(1)) <= 100:
                    scores["总体评分"] = m.group(1)
            if grade_col >= 0 and grade_col < len(row) and not scores["总体等级"]:
                v = row[grade_col].strip()
                m = re.fullmatch(r"([ABCD])\s*级?", v)
                if m:
                    scores["总体等级"] = m.group(1) + "级"

    # —— 第二步：正文正则兜底（汇总表缺失或解析不出来时用）——
    full_text = "\n".join(b["text"] for b in parsed["blocks"] if b["type"] == "text")

    # —— 第1.5步：BCI计算公式行提取（机场路等报告的格式）——
    # 格式如"左幅BCI＝BCIm ×0.15+ BCIs×0.40+ BCIx×0.45＝88.14"
    # 或"BCI＝BCIm ×0.15+ BCIs×0.40+ BCIx×0.45＝89.32"（无左右幅）
    # 桥面系BCIm的值可能在下一行（"=100.00"）
    # 用(?<![a-zA-Z])排除子项值（如BCIqmpz＝100.00中的100.00）
    def _bci_formula(prefix, var):
        """从BCI计算公式行提取最终值，返回(left_val, right_val)或(val, None)"""
        pat = prefix + var + r'\s*[=＝].*?(?<![a-zA-Z])[=＝]\s*(\d{1,3}(?:\.\d{1,2})?)'
        left_m = re.search(r'左幅' + pat, full_text, re.DOTALL)
        right_m = re.search(r'右幅' + pat, full_text, re.DOTALL)
        if left_m and right_m:
            return left_m.group(1), right_m.group(1)
        m = re.search(pat, full_text, re.DOTALL)
        if m:
            return m.group(1), None
        return None, None

    def _score_to_grade(v):
        try:
            f = float(v)
            return "A级" if f >= 90 else "B级" if f >= 80 else "C级" if f >= 66 else "D级"
        except (ValueError, TypeError):
            return None

    bci_specs = [
        ("总体", "", "BCI"),
        ("上部结构", "上部结构评分", "BCIs"),
        ("下部结构", "(?:下部结构)?", "BCIx"),
        ("桥面系", "桥面系", "BCIm"),
    ]
    for part_name, prefix, var in bci_specs:
        if not scores[f"{part_name}评分"]:
            left, right = _bci_formula(prefix, var)
            if left and right:
                if left == right:
                    scores[f"{part_name}评分"] = left
                else:
                    scores[f"{part_name}评分"] = f"{left}（左幅）/{right}（右幅）"
                lg, rg = _score_to_grade(left), _score_to_grade(right)
                if lg and rg and not scores[f"{part_name}等级"]:
                    if lg == rg:
                        scores[f"{part_name}等级"] = f"{lg}（左/右幅）"
                    else:
                        scores[f"{part_name}等级"] = f"{lg}（左幅）/{rg}（右幅）"
            elif left and not right:
                scores[f"{part_name}评分"] = f"{left}（左幅）/{left}（右幅）"
                lg = _score_to_grade(left)
                if lg and not scores[f"{part_name}等级"]:
                    scores[f"{part_name}等级"] = f"{lg}（左/右幅）"

    # 公路桥涵评级体系（一类/二类/三类，JTG H11-2004）：
    # 只认"X类（分数）"这种带括号总分的当前评定（如主桥"评定为二类（74.0）"），
    # 能同时拿到等级和总分；避免误匹配正文里历史年份的"二类桥""三类桥"描述。
    highway_grade_m = re.search(
        r"([一二三四五])\s*类\s*[（(]\s*(\d{1,3}(?:\.\d{1,2})?)\s*[)）]", full_text)
    if not scores["总体评分"]:
        m = re.search(r"BCI\s*[=＝]?\s*(\d{1,3}(?:\.\d{1,2})?)", full_text)
        if m:
            scores["总体评分"] = m.group(1)
        elif highway_grade_m:
            scores["总体评分"] = highway_grade_m.group(2)
        else:
            # 公路桥涵："主桥评分为73.4"形式（评分与等级分开写，无括号）
            m = re.search(
                r"(?:主桥|全桥|总体)[^。\n]{0,15}?评分为?[：:]?\s*(\d{1,3}(?:\.\d{1,2})?)", full_text)
            if m:
                scores["总体评分"] = m.group(1)
    if not scores["总体等级"]:
        m = re.search(r"(?:总体|整体)技术状况等级(?:评定|为)?[：: ]*([ABCD])\s*级", full_text)
        if m:
            scores["总体等级"] = m.group(1) + "级"
        elif highway_grade_m:
            scores["总体等级"] = highway_grade_m.group(1) + "类"
        else:
            # 人行通道等"一类/二类/三类"评级（无括号总分），
            # 句式如"技术状况总评：一类""满足一类技术标准"。
            m = re.search(
                r"(?:技术状况总评|技术等级|满足|达到|符合).{0,15}?([一二三四五])\s*类", full_text)
            if m:
                scores["总体等级"] = m.group(1) + "类"
    # 上部/下部/桥面系 的评分正文兜底
    # ⚠️ 必须校验 0~100：马桑溪长江大桥报告里"上部结构为179.0m+360.0m…"（桥跨长度）、
    # "索塔墩高164.01m"（塔高）都会被这个宽松正则误抓成评分，超出人类评分范围。
    for part_key in ["上部结构", "下部结构", "桥面系"]:
        if not scores[f"{part_key}评分"]:
            m = re.search(part_key + r"[^。\n]{0,40}?(\d{1,3}(?:\.\d{1,2})?)\s*分?", full_text)
            if m and 0 <= float(m.group(1)) <= 100:
                scores[f"{part_key}评分"] = m.group(1)

    # —— 第三步：等级填充，两条路（优先级经过 498 份官方标签实测校准）——
    #   路1【优先】评分→分数段推导：90/80/66 边界。
    #     标签统计一致率：总体96.2%、上部98.7%、下部98.9%、桥面94.9%。
    #     说明填标签的人主流就是"看分数按段填"。
    #   路2【兜底】正文"评定为X级"句式抽取。
    #     注意：报告里"评定为X级"是检测机构按 BSI（最差构件分）评的，
    #     与分数段可能不一致（如白房子桥面系80.50分但评定D级），
    #     与标签口径对齐的胜率低，所以只作无评分时的兜底。
    for part_key in ["总体", "上部结构", "下部结构", "桥面系"]:
        score_key = f"{part_key}评分"
        grade_key = f"{part_key}等级"
        if scores[grade_key]:
            continue
        # 路1：分数段推导
        if scores[score_key]:
            try:
                v = float(scores[score_key])
                if v >= 90:
                    scores[grade_key] = "A级"
                elif v >= 80:
                    scores[grade_key] = "B级"
                elif v >= 66:
                    scores[grade_key] = "C级"
                else:
                    scores[grade_key] = "D级"
                continue
            except ValueError:
                pass
        # 路2：正文"评定为X级"兜底（窗口放宽到80：部位名到等级之间常隔着长算式）
        if part_key != "总体":
            m = re.search(part_key + r"[^。\n]{0,80}?评定为\s*([ABCD])\s*级", full_text)
            if not m:
                m = re.search(part_key + r"[^。\n]{0,40}?([ABCD])\s*级", full_text)
            if m:
                scores[grade_key] = m.group(1) + "级"

    # —— 最终安全网：评分超出 0~100 一律置空 ——
    # 桥跨长度（179.0m）、塔高（164.01m）、桩号等数字混进评分字段都是致命脏值；
    # 组合写法（如"88.14（左幅）/89.32（右幅）"）float 解析失败则原样保留。
    for k in list(scores.keys()):
        if k.endswith("评分") and scores[k]:
            try:
                if not (0 <= float(scores[k]) <= 100):
                    scores[k] = ""
            except ValueError:
                pass

    # —— 左右幅双幅桥拼接（门控极窄，默认不触发）——
    # 仅当：①存在≥2组部位结构相同、数值不同的BCI汇总表；②narrative能明确
    # 反配"左幅/右幅+总体BCI"；③当前评分恰为其中一组的单值时，才按标签口径
    # 拼接为"X（左幅）/ Y（右幅）"。标签实证：'54.67（左幅）/ 77.64（右幅）'
    # '93.83（左幅）/86.56（右幅）'（空格差异被评测器归一）。
    try:
        _combine_dual_width_scores(scores, parsed, anchor_text)
    except Exception:
        pass
    return scores


def _combine_dual_width_scores(scores: dict, parsed: dict, full_text: str) -> None:
    """双幅桥BCI汇总表拼接；任何一步不确定即放弃，不改变单幅结果。"""
    groups = []
    for t in classify_tables(parsed)["bci_summary"]:
        rows = {c[0].strip(): [x.strip() for x in c[1:]] for c in t["rows"]
                if c and c[0].strip() in ("桥面系", "上部结构", "下部结构")}
        if set(rows) != {"桥面系", "上部结构", "下部结构"}:
            continue
        # 总体BCI = 三行共有的数值列；部位评分 = 该列之前的第一个数值列
        # （列位置法：部位分与总体分同值是合法情形，不能用"不等于common"排除）
        common = None
        common_j = -1
        for j in range(len(rows["上部结构"])):
            vals = [rows[p][j] for p in rows]
            if all(re.fullmatch(r"\d{1,3}(?:\.\d+)?", v) and 0 <= float(v) <= 100 for v in vals) \
                    and len(set(vals)) == 1:
                common = vals[0]
                common_j = j
                break
        if common is None:
            continue
        part_scores, grades = {}, {}
        for p, cells in rows.items():
            numeric = [j for j, c in enumerate(cells)
                       if re.fullmatch(r"\d{1,3}(?:\.\d+)?", c)
                       and 0 <= float(c) <= 100 and j < common_j]
            score = cells[numeric[0]] if numeric else ""
            grade = next((c for c in cells if re.fullmatch(r"[ABCDE]", c)), "")
            if not score or not grade:
                part_scores = None
                break
            part_scores[p] = score
            grades[p] = grade
        if part_scores is None or not all(
                re.fullmatch(r"\d{1,3}(?:\.\d+)?", v) for v in part_scores.values()):
            continue
        sig = repr(sorted(part_scores.items())) + repr(common)
        if any(g["sig"] == sig for g in groups):
            continue
        groups.append({"sig": sig, "part_scores": part_scores,
                       "grades": grades, "bci": common})
    if len(groups) < 2:
        return
    side_bci = {}
    for side, val in re.findall(r"(左幅|右幅)[^。]{0,40}?BCI\s*[=＝为]?\s*(\d{1,3}(?:\.\d{1,2})?)", full_text):
        side_bci.setdefault(side, val)
    if len(side_bci) < 2:
        return
    matched = {}
    for g in groups:
        for side, val in side_bci.items():
            if abs(float(g["bci"]) - float(val)) < 0.005:
                matched[side] = g
    if set(matched) != {"左幅", "右幅"}:
        return
    for part in ("总体", "上部结构", "下部结构", "桥面系"):
        if part == "总体":
            vals = [matched[s]["bci"] for s in ("左幅", "右幅")]
            grades = [matched[s]["grades"]["上部结构"] for s in ("左幅", "右幅")]
        else:
            vals = [matched[s]["part_scores"][part] for s in ("左幅", "右幅")]
            grades = [matched[s]["grades"][part] for s in ("左幅", "右幅")]
        key = f"{part}评分"
        if scores.get(key) in vals or not scores.get(key):
            scores[key] = f"{vals[0]}（左幅）/ {vals[1]}（右幅）"
        gkey = f"{part}等级"
        if all(grades) and scores.get(gkey, "") in (f"{g}级" for g in grades) | {""}:
            scores[gkey] = f"{grades[0]}级（左幅）/ {grades[1]}级（右幅）"


# ============================================================
# 4. 桥梁名称与报告日期
# ============================================================
def extract_bridge_name(parsed: dict) -> str:
    """
    找桥梁名称。优先顺序：
      ① 正文开头的标题行（如 "白房子中桥\n检测评估报告"）
      ② "xxx检测评估报告" / "xxx定期检测报告" 里的 xxx
      ③ 文件名兜底（剥掉编号前缀）
    坑点实录：
      - 封面标题常用空格排版："检 测 报 告"，词被空格断开，得先去空格再匹配
      - 匹配到的名字可能带修饰前缀："内环车行桥梁白房子中桥" 要剥成 "白房子中桥"
      - 训练集文件名带编号前缀："201310-011白房子中桥.doc"、"12-036人和立交…"
    """
    text_blocks = [b["text"] for b in parsed["blocks"] if b["type"] == "text"]
    head_text = "\n".join(text_blocks[:30])   # 只看开头 30 段，封面和第一章
    # 去掉排版空格（"检 测 报 告" → "检测报告"），否则正则匹配不到
    head_clean = re.sub(r"[ \t　]+", "", head_text)

    name = ""
    # 两遍匹配：第一遍保留换行（防跨段误接），第二遍把换行也去掉——
    # 决赛报告封面常见"xxx桥\n定期检测报告"（桥名和"检测"被换行断开），
    # 不去换行就永远匹配不上，只能落到文件名兜底。
    # 字符类含 -－/#：桥名本体可能带连字符（"DA-ED匝道桥"）或井号（"1#人行天桥"），
    # 不加的话"DA-ED匝道桥"会从"-"后截断成"ED匝道桥"。
    for hc in (head_clean, re.sub(r"\s+", "", head_text)):
        m = re.search(r"([\u4e00-\u9fa5A-Za-z0-9ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩⅪⅫⅰⅱⅲⅳⅴⅵⅶⅷⅸⅹⅺⅻ（）()\+－\-#·]+?(?:大桥|中桥|小桥|天桥|立交桥|立交|通道桥|桥式通道|跨线桥|匝道桥|隧道|通道))"
                      r"(?:检测|定期检测|评估)", hc)
        if m:
            name = m.group(1).strip()
            break
    if name:
        # 剥掉路线/区域修饰前缀，只留桥名本体
        # 例："内环车行桥梁白房子中桥" → "白房子中桥"
        name = re.sub(r"^.*?(?:高速公路|快速路|车行桥梁|人行桥梁|道路|立交工程)", "", name)
        name = _strip_org_prefix(name)
        # 泛名守卫：正文若只给出"无名桥/人行天桥/小桥"这类裸泛名，
        # 而文件名带桩号（"无名桥K4+800"），以文件名为准——同一场检测里
        # 有多座无名桥/人行天桥，裸泛名无法区分，标签必须用带桩号写法。
        if name and name not in ("无名桥", "人行天桥", "小桥", "中桥", "大桥",
                                 "跨线桥", "通道桥", "天桥"):
            return name

    # 文件名兜底：剥掉编号前缀和所有多余尾巴（规则集中在下面的小函数里）
    return _strip_org_prefix(clean_bridge_filename(parsed["doc_name"]))


def clean_bridge_filename(name: str) -> str:
    """
    把"文件名"清洗成"桥梁名称"。这是正文里没抓到桥名时的兜底，
    但清洗必须彻底，否则会把日期、"报告"等杂质当成桥名的一部分。

    分步剥除（顺序有讲究，先剥前缀再剥尾巴）：
      ① 编号前缀：201310-011、12-036、105-、73、【63】 等
      ② 尾部词组："桥梁检测评估报告""检测评估报告""检测报告""报告""检测"
      ③ 尾部日期：2017.11.21、2014.12.8、2015.01.05 等
      ④ 副本标记：(1)、(2)（同一个文件被另存的编号）
      ⑤ 孤立数字：桥名末尾误带的 0（如 "石子山中桥0"）
      ⑥ 整千桩号："+000" 尾巴（"K43+000" → "K43"）
    """
    # —— ⓪ 组织前缀（必须最先剥：后面的桩号剥除有"剥后≥5字"守卫，
    #     若先把"快二处-无名桥K4+800"剥成"快二处-无名桥"再剥前缀就来不及了——
    #     带 6 字前缀的 stem 会骗过长度守卫，把区分多座无名桥的桩号误剥掉）——
    name = _strip_org_prefix(name)

    # —— ① 剥编号前缀 ——
    # 年月日+短横线+序号："201310-011白房子中桥" → "白房子中桥"
    name = re.sub(r"^\d{6}-\d+\s*", "", name)
    # 数字+横线/顿号："12-036人和立交"、"105-高滩岩" → 去掉
    name = re.sub(r"^\d+[-、．.]\s*", "", name)
    # 【63】、[66] 这类方括号编号
    name = re.sub(r"^[【\[][0-9]+[】\]]\s*", "", name)
    # 数字紧跟顿号/逗号："73、成渝" → 去掉
    name = re.sub(r"^\d{1,3}\s*[、,，.]\s*", "", name)
    # 数字+纯空格+桥名："53   人行天桥K24+732"、"31 K1+637跨线桥" → 去掉
    # 关键：数字后面必须是【至少一个空格】且紧跟的是桥名类开头，防止误剥
    name = re.sub(r"^\d{1,3}[ ]+(?=[一-龥A-Za-z])", "", name)
    # 纯数字紧跟汉字（2-3位，如 "025杨公桥立交"）→ 去掉；但保留"1号桥"这种
    name = re.sub(r"^\d{2,3}(?=[一-龥])", "", name)

    # —— ④ 副本标记（先剥，免得影响后面匹配尾巴）——
    # "(1)"、"(2)" 是同一文件的另存编号，如 "...2017.11.21(1)"
    name = re.sub(r"[（(]\s*\d\s*[）)]\s*$", "", name)
    # 修订标记："（改）" 表示人工修改版，不属于桥名
    name = re.sub(r"[（(]\s*改\s*[）)]\s*$", "", name)
    # 决赛文件名尾部的等级/管线标注："（现A级）""（原B类，现B类，无管线）"
    # 含"现/原/类/级/管"字样的尾部括号组是检测标注，不是桥名的一部分
    # （注意保留 "（K28+140）" 这类桩号括号，其中不含这些字）
    name = re.sub(r"[（(][^）)]*(?:现|原|类|级|管)[^）)]*[）)]\s*$", "", name)

    # —— ③ 尾部日期：形如 2014.12.8 / 2017-11-21 / 2015.01.05 ——
    # 限定在字符串末尾；日期前面可能带连接符 "-"，一起剥掉（避免残留 "-"）
    name = re.sub(
        r"[-\s]*(?:20\d{2})\s*[.\-/年]\s*\d{1,2}\s*(?:[.\-/月]\s*\d{1,2})?\s*$",
        "", name)

    # —— ② 尾部词组：报告类文字（按长短排，长的先剥，避免剥一半）——
    for word in ["桥梁检测评估报告", "桥梁定期检测报告", "桥梁检测报告",
                 "检测评估报告", "定期检测报告", "检测报告", "评估报告",
                 "报告", "检测", "评估", "桥梁"]:
        if name.endswith(word):
            name = name[: -len(word)]
            break

    # —— 匝道编号大小写归一："c匝道" → "C匝道"（标签一律大写）——
    name = re.sub(r"(?<![A-Za-z])([a-z])(?=匝道)",
                  lambda m: m.group(1).upper(), name)

    # —— ⑤ 孤立数字：桥名末尾误带的编号，如 "石子山中桥0" → "石子山中桥" ——
    name = re.sub(r"(?<=[一-龥桥通道])\d+$", "", name)

    # —— ⑥ 整千桩号尾巴："K43+000" → "K43"（标签实证："上界路K43+000上跨桥"文件
    #     的标签桥名写"上界路K43上跨车行桥"，整千尾巴剥掉、非整千桩号保留）——
    name = re.sub(r"\+0{3}(?=\D|$)", "", name)

    return name.strip()


def extract_report_date(parsed: dict) -> str:
    """
    找报告出具日期。
    支持的线索（按先后）：
      ① 封面落款的中文大写日期（"二〇一三年十一月"）
      ② 封面/开头的阿拉伯数字日期（"2019年11月"）
      ③ 【表格】里的完整日期 —— 很多报告把"报告日期/签发日期"放在最后的
         签章表格里，只看开头正文会漏掉（这是之前"2016年11月22日"抓不到的原因）

    一个保护逻辑（防止把本来对的年月改成错的具体日）：
      只有当表格里最晚的完整日期【比开头日期更晚（跨月）】时，才认为它是
      报告出具日期；若和开头同月，说明那只是检测日期，仍返回开头的年月。
    """
    text_blocks = [b["text"] for b in parsed["blocks"] if b["type"] == "text"]
    head_text = "\n".join(text_blocks[:40])
    from code.parser.field_formats import chinese_cover_date
    cover_date = chinese_cover_date(head_text)
    if cover_date:
        return cover_date

    # —— ① 封面落款：中文大写日期 ——
    # 〇(U+3007)、○(U+25CB)、零(U+96F6) 三种"零"字符都要认
    m = re.search(r"二[〇○零]([一二三四五六七八九]{2})年(正|[一二三四五六七八九十]{1,3})月", head_text)
    if m:
        year = "20" + "".join(str("一二三四五六七八九".index(c) + 1) for c in m.group(1))
        return f"{year}年{_chinese_month_to_num(m.group(2))}月"

    # —— ② 开头常规阿拉伯日期 ——
    # 优先认【完整年月日】：封面"报 告 日 期 ：2021年6月8日"就是出具日期本身，
    # 标签口径带"日"（训练标签实证全部为"2018年12月12日"式），逐字判等下
    # 丢掉"日"该字段直接 0 分。只有开头没完整日期时才退回年月格式。
    m = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", head_text)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return f"{y}年{mo}月{d}日"

    m = re.search(r"(20\d{2})\s*年\s*(\d{1,2})\s*月", head_text)
    head_ym = None
    base_date = ""
    if m:
        head_ym = (int(m.group(1)), int(m.group(2)))
        base_date = f"{m.group(1)}年{int(m.group(2))}月"

    # —— ③ 扫描【正文 + 表格】，收集所有完整日期（带"日"或带三个数字）——
    full_dates = _collect_full_dates(parsed)
    if full_dates:
        latest = max(full_dates, key=lambda d: (d[0], d[1], d[2]))  # (年,月,日)
        # 开头没日期时，直接用最晚的完整日期兜底
        if head_ym is None:
            return f"{latest[0]}年{latest[1]}月{latest[2]}日"
        # 只有最晚完整日期"跨到更晚的月份"才采用（签章出具日晚于检测期）
        if (latest[0], latest[1]) > head_ym:
            return f"{latest[0]}年{latest[1]}月{latest[2]}日"

    return base_date


def _collect_full_dates(parsed: dict) -> list:
    """
    从正文和表格里收集所有"完整日期"（年+月+日），返回 [(年,月,日), ...]。
    认两种写法：
      - 中文：2016年11月22日
      - 点分：2014.7.24 / 2014-7-24 / 2014/7/24
    """
    dates = set()

    def scan(text: str):
        # 中文 "年月日"
        for m in re.finditer(
                r"(20\d{2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日?", text):
            dates.add((int(m.group(1)), int(m.group(2)), int(m.group(3))))
        # 点/横/斜分 "2014.7.24"（必须三段数字才算完整日期）
        for m in re.finditer(
                r"(20\d{2})[\.\-/](\d{1,2})[\.\-/](\d{1,2})(?!\d)", text):
            dates.add((int(m.group(1)), int(m.group(2)), int(m.group(3))))

    # 正文
    for b in parsed.get("blocks", []):
        if b.get("type") == "text":
            scan(b["text"])
    # 表格每个单元格
    for tbl in parsed.get("tables", []):
        for row in tbl.get("rows", []):
            for cell in row:
                scan(cell)

    # 过滤掉明显不合理的日期（月 1~12，日 1~31）
    return [(y, mo, d) for (y, mo, d) in dates
            if 1 <= mo <= 12 and 1 <= d <= 31]


# ============================================================
# 5. 上一次检测信息（判断"是否新增"的依据）
# ============================================================
def extract_previous_info(parsed: dict, curr_date: str = "") -> dict:
    """
    从报告中找出"上一次检测"的信息：
      {
        "has_compare": 是否有可对比的上一次检测,
        "prev_score":  上一次总体评分（找不到为空）,
        "prev_grade":  上一次总体等级,
        "prev_text":   描述上一次检测状况的正文段落（给大模型做对比分析用）,
      }
    curr_date —— 当前报告日期（如 "2021年6月8日"），用于排除"本次检测"锚点；
                 历史锚点必须早于报告年份，否则本次 BCI 会被误当成上一次。

    P1 升级：各检测机构的"跨期对比"写法五花八门，实测有三类载体，都要兜住——
      ① 正文小节："上一次检测状况""㈤本次检查主要病害与上次检查主要病害的对比"
                 "10 与2014年检查结果对比分析""4.9本次检测结果与上次对比"
                 "7 历次检测结果对比分析"等（旧版只认"上一次检测"四个字，漏一大片）；
      ② 表格单元格大段叙述："对比2012年桥面系：…""XXX上次检测时间为2012年11月…"；
      ③ 结构化对照表："检测时间|2014年|2016年|对比结果"这类按部位对照的表。
    """
    info = {"has_compare": False, "prev_score": "", "prev_grade": "", "prev_text": ""}
    history_ranges = _previous_section_ranges(parsed)
    history_sections = ["\n".join(b["text"] for b in parsed["blocks"][start + 1:end]
                                  if b.get("type") == "text")
                        for start, end in history_ranges]
    history_text = "\n".join(history_sections)
    # 只对明确历史章节中的否定句生效，不把“无上次线形/频率数据”泛化为无历史。
    denies_history = re.search(
        r"(?:本桥|该桥)(?:之前)?未进行过(?:定期)?(?:检测|检查)"
        r"|(?:未见|没有|无)(?:以往|历年|往年)(?:桥梁)?(?:桥检报告|检测报告|检测记录)",
        history_text)
    history_score, history_grade = _historical_rating(history_text)
    if denies_history and not history_score and not history_grade:
        return info

    text_blocks = [b for b in parsed["blocks"] if b["type"] == "text"]
    full_text = "\n".join(b["text"] for b in text_blocks)

    # —— 触发"开始收集对比正文"的小节标题（去空白后匹配，兼容"上一次 检测"等排版）——
    start_pats = [
        r"上一?次检测状况", r"上一?次检测情况", r"上一?次检查状况",
        r"上一?次检测[^。\n]{0,12}(结果|病害|状况|情况|对比)",
        r"主要病害.{0,10}对比",          # ㈤本次检查主要病害与上次检查主要病害的对比
        r"本次.{0,6}检查?结果与上次",    # 2.7本次检查结果与上次检查结果的对比
        r"上一?次检查?结果.{0,6}对比",
        r"检测结果与上次对比", r"检查结果与上次对比",
        r"与?\s*20\d{2}\s*年?检查?结果?对比分析",  # 10 与2014年检查结果对比分析
        r"历[次届]检测结果对比", r"历[次届]检查结果对比",
        r"外观检测结果对比", r"检查结果对比分析", r"检测结果对比分析",
    ]
    start_res = [re.compile(p) for p in start_pats]
    # 明显不是对比章节、不应触发的噪声（线形/索力/高程等专项测量对比）
    noise_res = [re.compile(p) for p in
                 ("线形", "索力", "高程", "挠度", "应变", "静荷", "动载", "荷载试验",
                  "交通量", "测点", "尺寸", "实测值与设计值", "技术状况评定方法")]

    def _is_start_title(t: str) -> bool:
        tn = re.sub(r"\s+", "", t)
        if len(tn) > 45:
            return False
        if any(p.search(tn) for p in noise_res) and not any(
                p.search(tn) for p in start_res[:5]):
            return False
        return any(p.search(tn) for p in start_res)

    # 收集正文：扫描所有触发标题（一份报告可能有多个对比小节，如
    # "1.2 上一次检测状况"+"7 历次检测结果对比分析"），逐节收集其后正文。
    # 关键坑：每个标题都会先在【目录】出现一次、正文再出现一次，目录项
    # 后面紧跟的是别的目录标题/页码，无法靠"下一行长啥样"100%区分。
    # 根治：同一标题只取它【最后一次出现】的位置——目录永远在前，
    # 最后一次必是正文标题。
    def _heading_like(tn: str) -> bool:
        if len(tn) > 45:
            return False
        return bool(
            re.match(r"^\d+(\.\d+){0,2}(?:\s|\u3000)*\S", tn)
            or re.match(r"^[一二三四五六七八九十]+[、\s\u3000]", tn)
            or re.match(r"^第[一二三四五六七八九十\d]+[章节]", tn)
            or re.match(r"^[㈠-㈩（(][一二三四五六七八九十\d]*[）)]?", tn)
            or tn.startswith(("附录", "前言", "检测报告首页", "综合结论", "检测结论"))
        )

    def _toc_tail(t: str) -> bool:
        """目录行：短、带引导点线或以页码（39 / - 23 -）结尾。"""
        if len(t) > 50:
            return False
        return bool(re.search(r"[.．。…·]{3,}\s*\d+$", t)
                    or re.search(r"[\s\-—]\s*\d{1,3}\s*$", t))

    def _title_key(t: str) -> str:
        """标题归一：去空白、去末尾页码（'…对比 39'/'…对比 - 23 -'）、
        去开头章节编号（'10 与2014…' 与正文 '与2014…' 视为同一标题），
        这样目录项和正文项合并为同一个 key，只保留最后一次（正文）位置。"""
        tn = re.sub(r"\s+", "", t)
        tn = re.sub(r"[-－—]\s*\d{1,3}\s*[-－—]?$", "", tn)
        tn = re.sub(r"\d{1,3}$", "", tn)
        tn = re.sub(r"^\d+(?:\.\d+)*", "", tn)   # 去开头章节号（10 / 4.9 / 7.1.1）
        return tn

    tb = text_blocks
    last_pos = {}
    for i, b in enumerate(tb):
        if _is_start_title(b["text"]):
            last_pos[_title_key(b["text"])] = i
    trigger_set = set(last_pos.values())

    prev_paras = []
    seen_para = set()
    for bi in sorted(trigger_set):
        content_cnt = 0
        heading_streak = 0   # 连续标题行计数：目录触发器后面会连串标题，据此放弃该触发点
        for nb in tb[bi + 1:bi + 40]:
            u = nb["text"]
            us = u.strip()
            if not us:
                continue
            is_head = _is_start_title(us) or _heading_like(us)
            if content_cnt > 0 and is_head:
                break                       # 已收到正文后遇到下一标题 → 本节结束
            if content_cnt == 0:
                if is_head:
                    heading_streak += 1
                    if heading_streak >= 6:
                        break               # 连 6 个标题还没见到正文 → 这是目录项，放弃
                    continue
                if _toc_tail(us):
                    continue
            if us in seen_para:
                continue
            seen_para.add(us)
            prev_paras.append(us)
            content_cnt += 1
            if content_cnt >= 25:
                break

    # —— 表格载体：把"对比段/对照表"的文字也收进来 ——
    table_paras = []
    # 单元格叙述必须【开头】就是对比内容（见下方说明）
    cell_start_pat = re.compile(
        r"^\s*(对比\s*20\d{2}\s*年"
        r"|[^。\n]{0,30}上一?次检测时间为?\s*20\d{2}"
        r"|[^。\n]{0,20}上一?次检查.{0,6}主要病害)")
    for table in parsed.get("tables", []):
        rows = [table["header"]] + table.get("rows", [])
        header_join = " ".join(table["header"])
        years_in_header = set(re.findall(r"(20\d{2})\s*年", header_join))
        # ③ 结构化"部位级对照汇总表"，实测三种表头：
        #    "检测时间|2014年|2016年|对比结果"（大佛寺2016）
        #    "位置|2011年检查主要病害|2014年检测主要病害|有无发展"（人和立交）
        #    "位置|上次检测主要病害|本次检测主要病害|有无发展"（虾子蝙，表头无年份）
        # 这种表按部位概括、行数少（≤40），以此和形态A逐病害明细表区分
        # （明细表历史列是"同年两次检查"，表头只有1个年份，且动辄上百行）。
        compare_col_kw = ("对比结果", "有无发展", "发展情况", "历次",
                          "上次检测主要病害", "上次检查主要病害", "上一次检测",
                          "上次主要病害", "历史主要病害")
        is_summary_compare = (
            len(table.get("rows", [])) <= 40 and (
                len(years_in_header) >= 2
                or any(k in header_join for k in compare_col_kw)
            )
        )
        # 排除"测量数据表"：线形/高程/索力/坐标对比也有两个年份列，但与病害无关
        is_measure_table = any(k in header_join for k in
                               ("测点", "测量结果", "测量值", "高程", "差值", "纵坡",
                                "挠度", "索力", "坐标", "基准点"))
        if is_summary_compare and not is_measure_table:
            for r in rows:
                line = " | ".join(c for c in r if c)
                if line.strip(" |"):
                    table_paras.append(line)
            continue
        # ② 单元格内大段对比叙述——必须【开头】就是对比内容。
        # 不能只在单元格深处出现"上次"二字就算：封面"检测结果"单元格是本次
        # 病害总结，只是文末提了一句"与上次相比"，收进来会让大模型把本次当上次。
        for r in rows:
            for cell in r:
                if not cell or cell in table_paras or cell in seen_para:
                    continue
                if cell_start_pat.search(cell) and len(cell) >= 20:
                    table_paras.append(cell)

    # 明确历史章节优先且完整收集（包括内部子节）；其余对比载体保持兼容。
    all_prev = list(dict.fromkeys(history_text.splitlines() + prev_paras + table_paras))
    info["prev_text"] = "\n".join(all_prev)[:6000]

    # 上一次评分/等级
    # 关键：正文里"本次 BCI=xx"和"上次 BCI=yy"并存，必须只在【以"上次/上一次"
    # 开头的那句话】里找，不能误抓本次分数。
    prev_sent_pat = re.compile(r"上一?次[^。\n]{0,150}")
    for sent in prev_sent_pat.findall(full_text):
        m = re.search(r"BCI\s*[=＝]\s*(\d{1,3}(?:\.\d{1,2})?)", sent)
        if not m:
            m = re.search(r"(?:评分|指数)[^0-9]{0,10}(\d{1,3}(?:\.\d{1,2})?)", sent)
        if m and not info["prev_score"]:
            info["prev_score"] = m.group(1)
            info["has_compare"] = True
        mg = re.search(r"评定为\s*([ABCD])\s*级|([ABCD])\s*级", sent)
        if mg and not info["prev_grade"]:
            grade = mg.group(1) or mg.group(2)
            info["prev_grade"] = grade + "级"
            info["has_compare"] = True

    # 兼容旧逻辑（兜底）：如果上面按句没找到，再用宽松的全文搜索
    if not info["prev_score"]:
        m = re.search(r"上一?次[^。\n]{0,150}?BCI\s*[=＝]?\s*(\d{1,3}(?:\.\d{1,2})?)", full_text)
        if m:
            info["prev_score"] = m.group(1)
            info["has_compare"] = True
    if not info["prev_grade"]:
        m = re.search(r"上一?次[^。\n]{0,150}?([ABCD])\s*级", full_text)
        if m:
            info["prev_grade"] = m.group(1) + "级"
            info["has_compare"] = True

    # 明确历史章节是评分的唯一时间域，不用全文900字窗口跨到本次结论。
    # 有历史章节但没给分（如砂糖树），必须保持缺失，不能从后续正文补值。
    if history_sections:
        info["prev_score"] = history_score
        info["prev_grade"] = history_grade
        info["has_compare"] = bool(history_score or history_grade)
    elif not info["prev_score"]:
        # 兼容没有独立历史章节、同一段自述往年检查结果的旧报告。
        # 限同一原文段落且要求“结果如下”；不得跨段、跨标题或覆盖已有历史值。
        ym = re.search(r"(20\d{2})", curr_date or "")
        curr_year = int(ym.group(1)) if ym else None
        candidates = []
        if curr_year:
            for block in text_blocks:
                paragraph = block["text"]
                anchor = re.search(r"于\s*(20\d{2})\s*年[^。\n]{0,100}(?:进行了|开展了|完成了)"
                                   r"[^。\n]{0,100}(?:检查|检测|评定|评估)[^。\n]{0,30}结果如下", paragraph)
                if not anchor or int(anchor.group(1)) >= curr_year:
                    continue
                sc, gr = _historical_rating(paragraph[anchor.end():])
                if sc or gr:
                    candidates.append((int(anchor.group(1)), sc, gr))
        if candidates:
            latest = max(y for y, _, _ in candidates)
            latest_values = {(sc, gr) for y, sc, gr in candidates if y == latest}
            if len(latest_values) == 1:
                sc, gr = next(iter(latest_values))
                info["prev_score"] = sc
                info["prev_grade"] = gr
                info["has_compare"] = True

    # —— 文件名兜底：官方报告文件名自带"（原X级，现Y级）"标注 ——
    if not info["prev_grade"]:
        m = re.search(r"原\s*([ABCD])\s*[级类]", parsed["doc_name"])
        if m:
            info["prev_grade"] = m.group(1) + "级"
            info["has_compare"] = True

    # "本次为第一次检测 / 无历次检测结果 / 无外观检测对比 / 未开展过检测 / 不能
    # 进行对比" 这类纯否定句不算有对比。否则无对比年度的报告会被误判成有对比，
    # LLM 会凭空判出"已发现"——基线 4 份无对比年度报告因此 31 行全错。
    _NO_CMP_RE = re.compile(
        r"为?(?:第一次|首次)(?:定期)?检测|无历次检测结果|无往年检测记录|"
        r"无外观检测对比|未开展过(?:定期)?检测|无对比数据|未进行对比|不能进行对比")
    _DISEASE_HINT_RE = re.compile(
        r"裂缝|渗水|泛碱|破损|露筋|锈蚀|剥落|脱落|开裂|堵塞|磨损|麻面|空洞|"
        r"杂物|垃圾|杂草|缺失|变形|断裂|错位|积水|沉陷|沉降")
    _head = "\n".join(all_prev[:1])
    if (bool(_NO_CMP_RE.search(_head))
            and not _DISEASE_HINT_RE.search(_head)
            and not info["prev_score"] and not info["prev_grade"]):
        info["has_compare"] = False
        info["prev_text"] = ""
    elif all_prev:
        info["has_compare"] = True
    return info


# ============================================================
# 6. 一把梭：完整解析一份报告
# ============================================================
def parse_report(docx_path: str, use_cache: bool = True,
                 orig_path: str = None) -> dict:
    """
    对一份报告做完整解析，返回后续模块需要的所有结构化数据。
    这是本模块对外的统一入口。

    参数：
        docx_path —— 实际用于解析的 docx 文件路径（可能是 .doc 转换后的缓存路径）
        orig_path —— 原始报告文件路径（.doc/.docx）。
                     传进来后，doc_name 和 file_path 会用原始文件名，
                     避免 .doc 转 .docx 后缓存文件名带指纹后缀，导致和官方文件名对不上。
    """
    parsed = parse_docx(docx_path, use_cache=use_cache)
    # 若有原始路径，用它覆盖 doc_name / file_path（doc_name 是最终输出的 key，必须用原名）
    if orig_path:
        parsed["doc_name"] = os.path.splitext(os.path.basename(orig_path))[0]
        parsed["file_path"] = orig_path
    report_date = extract_report_date(parsed)
    return {
        "doc_name": parsed["doc_name"],
        "file_path": parsed["file_path"],
        "layout": parsed.get("layout", "normal"),   # single_table=整篇一张大表的特殊排版
        "bridge_name": extract_bridge_name(parsed),
        "report_date": report_date,
        "scores": extract_scores(parsed),
        "diseases": extract_disease_rows(parsed),
        "previous": extract_previous_info(parsed, curr_date=report_date),
        "blocks": parsed["blocks"],       # 原文块（问答检索、溯源要用）
        "tables": parsed["tables"],
    }


# ------------------------------------------------------------
# 内部小工具
# ------------------------------------------------------------
def _find_col(header: list, candidates: list) -> int:
    """在表头里找列名，返回列下标；找不到返回 -1。"""
    for name in candidates:
        for i, h in enumerate(header):
            if name in h:
                return i
    return -1


def _first_number(row: list) -> str:
    """取0至100的完整数字单元格，保留原有精度，不误取相邻权重。"""
    for cell in row:
        m = re.fullmatch(r"(\d{1,3}(?:\.\d+)?)", cell.strip())
        if m and 0 <= float(m.group(1)) <= 100:
            return m.group(1)
    return ""


def _first_grade(text: str) -> str:
    """从一段文本里找等级（A级/B级/C级/D级，或 合格/不合格）。"""
    m = re.search(r"([ABCD])\s*级", text)
    if m:
        return m.group(1) + "级"
    if "不合格" in text:
        return "不合格"
    if "合格" in text:
        return "合格"
    return ""


def _chinese_month_to_num(cn: str) -> int:
    """
    把中文月份写法转成数字。
    支持：正(=1)、一~九、十、十一、十二。
    """
    if cn == "正":
        return 1
    digit_map = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
                 "六": 6, "七": 7, "八": 8, "九": 9}
    if cn in digit_map:
        return digit_map[cn]
    if cn == "十":
        return 10
    if cn == "十一":
        return 11
    if cn == "十二":
        return 12
    return 0   # 实在不认识就返回 0，调用方兜底


def _previous_section_ranges(parsed: dict) -> list:
    """定位正文中明确的“上一次检测状况”章节，排除带页码的目录项。

    以同级/上级数字章节结束，不在“一、外观检查”“七、检测结论”等
    内部小节处截断。只有找到可靠结束边界才收录，绝不向全文末尾扩窗。
    返回 blocks 的半开区间，包含起始标题，不包含下一章节。
    """
    blocks = parsed.get("blocks", [])
    ranges = []
    for start, block in enumerate(blocks):
        if block.get("type") != "text":
            continue
        title = re.sub(r"\s+", "", block["text"])
        match = re.fullmatch(
            r"(?:(\d{1,2}(?:\.\d{1,2})*)[、.]?)?上一?次(?:检测|检查)(?:状况|情况|结果)",
            title)
        if not match:
            continue
        chapter = tuple(int(n) for n in match.group(1).split(".")) if match.group(1) else ()
        for end in range(start + 1, len(blocks)):
            following = blocks[end]
            if following.get("type") != "text":
                continue
            text = re.sub(r"\s+", "", following["text"])
            if len(text) > 45:
                continue
            heading = re.match(r"^(\d{1,2}(?:\.\d{1,2})*)(?![\d.])([\u4e00-\u9fff].*)$", text)
            if not heading:
                continue
            number = tuple(int(n) for n in heading.group(1).split("."))
            if (chapter and len(number) <= len(chapter) and number > chapter) or (
                    not chapter and len(number) == 1 and heading.group(2).startswith(
                        ("检测目的", "检测依据", "检测内容", "本次检测", "检测结果"))):
                ranges.append((start, end))
                break
    return ranges


def _current_scoring_view(parsed: dict) -> dict:
    """剔除明确历史章节中的正文/表格；不修改原始解析缓存。"""
    ranges = _previous_section_ranges(parsed)
    if not ranges:
        return parsed
    excluded = {i for start, end in ranges for i in range(start, end)}
    historical_tables = {b["table_index"] for i, b in enumerate(parsed["blocks"])
                         if i in excluded and b.get("type") == "table"}
    return {**parsed,
            "blocks": [b for i, b in enumerate(parsed["blocks"]) if i not in excluded],
            "tables": [t for i, t in enumerate(parsed["tables"])
                       if t.get("index", i) not in historical_tables]}


def _historical_rating(text: str) -> tuple:
    """只在已界定的历史正文中取总体值；冲突不猜，主桥与引桥不合并。"""
    # 马桑溪等I类桥梁：与当前总体采用主桥口径一致，绝不回退到引桥Dr。
    main = re.findall(
        r"主桥[^。；;\n]{0,100}?Dr\s*(?:[=＝]|为)\s*(\d{1,3}(?:\.\d+)?)"
        r"[^。；;\n]{0,30}?评定为\s*([一二三四五])\s*类", text)
    if main:
        values = {(s, g + "类") for s, g in main if 0 <= float(s) <= 100}
        return next(iter(values)) if len(values) == 1 else ("", "")
    pairs = set()
    grades = set()
    for paragraph in text.splitlines():
        grade = re.search(r"(?:整体|总体)技术状况等级(?:评定为|为)\s*([ABCDE])\s*[级类]", paragraph)
        if grade:
            grades.add(grade.group(1) + "级")
        bci = re.search(r"(?<![A-Za-z])BCI\s*(?:[=＝]|为)\s*(\d{1,3}(?:\.\d+)?)", paragraph)
        if bci and 0 <= float(bci.group(1)) <= 100:
            after_score = paragraph[bci.end():]
            same_sentence = re.split(r"[。；;\n]", after_score, maxsplit=1)[0]
            local_grade = re.search(r"评定为\s*([ABCDE])\s*[级类]", same_sentence)
            pairs.add((bci.group(1), local_grade.group(1) + "级" if local_grade else ""))
    if len(pairs) == 1:
        return next(iter(pairs))
    if pairs:  # 多个不同总体结果：不能任取第一个，也不能拼不同年份的分数和等级。
        return "", ""
    return "", next(iter(grades)) if len(grades) == 1 else ""


def _strip_org_prefix(name: str) -> str:
    """
    剥掉组织前缀，对齐训练集标签的桥梁名称规范（标签一律不带前缀）：
      "三处-凤中立交2号拓宽桥" → "凤中立交2号拓宽桥"
      "快二处-无名桥K4+800"    → "无名桥K4+800"
      "2020大桥处-马桑溪长江大桥" → "马桑溪长江大桥"
    实证：训练集标签里是"渝遂立交A线1号桥""彭家堡分离式立交桥""砂糖树人行天桥"，
    均无"一处-/二处-/三处-/四处-/快一处-/快二处-/2020大桥处-"等前缀。
    注意：桩号要【保留】——标签实证"上界路K45+735无名桥""人行天桥K40+924"
    都带桩号；标签桥名来自报告内页标题（"K43+000上跨桥"文件的标签写
    "上界路K43上跨车行桥"，与文件名不同、与标题一致）。
    """
    name = re.sub(r"^(?:快)?[一二三四五六七八九十]处\s*[-－—]?\s*", "", name)
    name = re.sub(r"^\d{0,4}大桥处\s*[-－—]?\s*", "", name)
    from code.parser.field_formats import clean_title_artifacts
    return clean_title_artifacts(name)
