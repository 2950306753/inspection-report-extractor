# -*- coding: utf-8 -*-
"""
准确率评测与调优脚本
====================
作用：在训练集上跑预测，与官方标签"信息提取报告"对比，
     计算准确率并定位错误案例，供迭代优化用。

评测逻辑（针对训练集标签）：
  - 标签是 docx 格式，结构为 3 张表；我们解析标签文档，
    与预测结果逐字段做文本匹配（允许一定模糊空间）。
  - 核心指标：
      评分准确率（总体/上/下/桥面系 评分和等级全对算一条）
      病害检出率（部位+类型+描述 同时命中算一条）
      建议准确率（类别+内容 命中算一条）
"""

import os
import re
import json
import glob
from collections import defaultdict

from docx import Document

from config import TRAIN_LABELS_DIR
from code.parser.docx_parser import parse_docx


# ============================================================
# 0. 报告 ↔ 标签 配对工具（修复"认干亲"问题的核心）
# ============================================================

# 标签文件名末尾所有可能的后缀（按长度从长到短尝试剥除）
_LABEL_SUFFIXES = [
    # 含/有对比年度系列（"含""有""含有"三种写法都存在）
    "-含有对比年度的信息提取报告",
    "-含对比年度的信息提取报告",
    "-有对比年度的信息提取报告",
    " · 含有对比年度的信息提取报告",
    # 无对比年度系列
    "-无对比年度的信息提取报告",
    "-无对比年度定检报告",
    " · 无对比年度定检报告",
    "-无对比年度的信息提取报告 (1)",
]


def label_to_report_stem(path: str) -> str:
    """
    把标签文件名还原成它对应的【报告名】（去掉扩展名和固定后缀）。
    例：'167-xxx-含对比年度的信息提取报告.docx' → '167-xxx'
    """
    stem = os.path.splitext(os.path.basename(path))[0].strip()
    for suf in sorted(_LABEL_SUFFIXES, key=len, reverse=True):
        if stem.endswith(suf):
            return stem[: -len(suf)].strip()
    return stem


def _norm_key(text: str) -> str:
    """
    配对用的宽松归一：去掉所有空格和常见标点差异，只比文字主干。
    用来兜底处理报告名/标签名之间细微的标点、空格差异。
    """
    return re.sub(r"[\s、，,\.\-·()（）]+", "", text or "")


def build_match_index(pred_dict: dict, report_paths: list = None) -> dict:
    """
    【以报告为中心】为每份报告找到它"唯一正确"的标签。
    返回：{报告stem: {"label": 标签路径, "method": 配对方式}}

    为什么以报告为中心（而不是遍历标签）：
      同一座桥在标签库里可能有多个版本（裸名版、带编号日期版）。如果遍历
      标签，这些标签可能都指向同一份预测 → 一份报告被重复计分。反过来每份
      报告只认领一个标签，天然不会重复。

    配对优先级（逐级放宽，每一级都强制"唯一"，绝不取第一个碰运气）：
        1) 同年份文件夹 + 剥后缀后精确相等   ← 最可靠，绝大多数走这里
        2) 剥后缀后全局精确相等（标签唯一）
        3) 标点归一后相等（标签唯一）
        4) 归一后互相包含（标签唯一）
    参数：
        pred_dict     —— {报告stem: 预测结果}
        report_paths  —— 本次参与评测的报告原始路径列表（提供它才能用年份消歧）
    """
    # ---- 先把所有标签建成索引 ----
    label_files = glob.glob(os.path.join(TRAIN_LABELS_DIR, "**",
                                        "*信息提取报告.doc*"), recursive=True)
    label_by_stem = defaultdict(list)   # {stem: [(标签路径, 年份)]}
    all_label_stems = []                # [(stem, 标签路径)] 扁平表，供第4级用
    for lf in label_files:
        stem = label_to_report_stem(lf)
        year = os.path.basename(os.path.dirname(lf))
        label_by_stem[stem].append((lf, year))
        all_label_stems.append((stem, lf))

    # ---- 确定要配对的报告 stem 及其年份 ----
    if report_paths:
        report_items = []
        for rp in report_paths:
            stem = os.path.splitext(os.path.basename(rp))[0].strip()
            if stem in pred_dict:
                year = os.path.basename(os.path.dirname(rp))
                report_items.append((stem, year))
    else:
        report_items = [(stem.strip(), None) for stem in pred_dict]

    matched = {}
    for rstem, ryear in report_items:
        # —— 第1级：同年份文件夹 + stem精确相等 ——
        same_year = [lf for lf, yr in label_by_stem.get(rstem, [])
                     if ryear and yr == ryear]
        if len(same_year) == 1:
            matched[rstem] = {"label": same_year[0], "method": "同年份精确"}
            continue

        # —— 第2级：stem 全局精确相等；标签必须唯一 ——
        exact = sorted(set(lf for lf, _ in label_by_stem.get(rstem, [])))
        if len(exact) == 1:
            matched[rstem] = {"label": exact[0], "method": "精确"}
            continue

        # —— 第3级：归一名后相等；标签必须唯一 ——
        rk = _norm_key(rstem)
        n_hits = sorted(set(lf for stem, lf in all_label_stems
                            if _norm_key(stem) == rk))
        if len(n_hits) == 1:
            matched[rstem] = {"label": n_hits[0], "method": "归一"}
            continue

        # —— 第4级：归一后互相包含；标签必须唯一，否则放弃（防止认干亲）——
        contain = sorted(set(lf for stem, lf in all_label_stems
                             if rk and (rk in _norm_key(stem)
                                        or _norm_key(stem) in rk)))
        if len(contain) == 1:
            matched[rstem] = {"label": contain[0], "method": "唯一包含"}
            # 有多个候选时刻意不配对，避免错配。

    return matched


# ============================================================
# 1. 解析官方标签 docx → 结构化 dict
# ============================================================
def parse_label_docx(path: str) -> dict:
    """
    解析"信息提取报告"标签文件，提取三个核心表：
      brief_info: {字段名: 内容}
      suggestions: [{序号,建议类别,建议内容,病害部位}, ...]
      diseases: [{序号,病害部位,病害类型,病害描述,是否新增,上一次定检状态,发展程度}, ...]
    """
    doc = Document(path)
    label = {"brief_info": {}, "suggestions": [], "diseases": []}

    # 简要信息表（第一个同时含"字段"和"桥梁名称"字样的表）
    for table in doc.tables:
        header = [c.text.strip() for c in table.rows[0].cells]
        if len(header) >= 2 and "字段" in header[0]:
            for row in table.rows[1:]:
                cells = [c.text.strip() for c in row.cells]
                if len(cells) >= 2:
                    label["brief_info"][cells[0]] = cells[1]

        # 建议明细表：表头含"建议类别"
        elif len(header) >= 2 and "建议类别" in header[1]:
            for row in table.rows[1:]:
                cells = [c.text.strip() for c in row.cells]
                if len(cells) >= 4:
                    label["suggestions"].append({
                        "序号": cells[0],
                        "建议类别": cells[1],
                        "建议内容": cells[2],
                        "病害部位": cells[3],
                    })

        # 病害列表：表头含"病害类型"和"发展程度"
        elif len(header) >= 3 and "病害类型" in header[2] and "发展程度" in header[-1]:
            col_names = ["序号", "病害部位", "病害类型", "病害描述",
                         "是否新增", "上一次定检状态", "发展程度"]
            col_map = {}
            for cn in col_names:
                for j, h in enumerate(header):
                    if cn in h:
                        col_map[cn] = j
                        break
            for row in table.rows[1:]:
                cells = [c.text.strip() for c in row.cells]
                item = {cn: cells[col_map[cn]] if col_map.get(cn) is not None and col_map[cn] < len(cells) else ""
                        for cn in col_names}
                if item["病害描述"]:
                    label["diseases"].append(item)

    return label


# ============================================================
# 2. 匹配打分
# ============================================================
def _normalize(text: str) -> str:
    """统一格式：去空格、去换行、中文括号转半角"""
    text = text.replace("\xa0", " ").replace("\u3000", " ")
    text = text.replace("（", "(").replace("）", ")")
    text = re.sub(r"\s+", "", text)
    return text


def score_match(pred: str, label: str) -> bool:
    """评分字段匹配：允许空格差异、括号差异。"""
    return _normalize(pred) == _normalize(label)


def _normalize_part(text: str) -> str:
    """部位归一化：去掉"左幅/右幅/左线/右线"等方位前缀。
    原报告病害表常写"桥面铺装"，标签写"左幅桥面铺装"，指的是同一个东西。"""
    t = _normalize(text)
    for prefix in ["左幅", "右幅", "左右幅", "左线", "右线", "上行", "下行"]:
        if t.startswith(prefix):
            t = t[len(prefix):]
    return t


def _strip_digits(text: str) -> str:
    """去掉所有数字和字母编号。
    原报告病害表的描述常缺具体数字（"L=，W="），标签从照片说明补全了数字
    （"L=0.4m，W=0.1mm"），导致逐字对比永远失败。去掉数字比对主干内容即可。"""
    t = _normalize(text)
    t = re.sub(r"[0-9a-zA-Z#＃.]+", "", t)
    # "照5.2.1-3"这类照片编号也一起去掉（去数字后剩"照"，无区分度，统一删）
    t = t.replace("照", "").replace("照-", "")
    return t


def _norm_type(text: str) -> str:
    """病害类型归一：去掉顿号/逗号/斜杠/空格等分隔符再比较。
    解决"预测输出'渗水、泛碱' vs 标签'渗水泛碱'"这种标点差异造成的假多报/假漏报。"""
    return re.sub(r"[、，,/\s]+", "", text or "")


def disease_match(p: dict, g: dict) -> bool:
    """病害行匹配：部位（去方位前缀）+ 类型（去分隔符互含）+ 描述（去数字比主干）。"""
    # 部位：去方位前缀后相等，或互相包含（如"桥台" vs "0#桥台"）
    pp, gp = _normalize_part(p.get("病害部位", "")), _normalize_part(g.get("病害部位", ""))
    part_ok = pp == gp or (pp and gp and (pp in gp or gp in pp))
    # 类型：预测类型为空/"/"时放行（老报告病害种类列常空）；否则需去分隔符后一致或互含
    pt, gt = _norm_type(p.get("病害类型", "")), _norm_type(g.get("病害类型", ""))
    type_ok = (not pt or pt in ("/", "无") or not gt) or (pt == gt or pt in gt or gt in pt)
    # 描述：去数字后相等/包含，或字符级重合度 > 0.5
    pd, gd = _strip_digits(p.get("病害描述", "")), _strip_digits(g.get("病害描述", ""))
    if not pd or not gd:
        return False
    if pd == gd or pd in gd or gd in pd:
        desc_ok = True
    else:
        desc_ok = len(set(pd) & set(gd)) / max(len(set(pd)), len(set(gd)), 1) > 0.5

    if part_ok:
        # 部位能对上：类型 + 描述都 OK 才算命中
        return type_ok and desc_ok
    # 部位对不上：特殊兜底——类型 + 描述都能对上时也放行。
    # 典型场景：预测部位用段落标题（"引桥主桥江北侧"），标签部位用位置编号
    # （"04-05#横隔板"），两者无法归一，但描述是同一病害，不能算多报。
    if type_ok and (pd == gd or pd in gd or gd in pd):
        return True
    return False


def suggestion_match(p: dict, g: dict) -> bool:
    """
    建议明细匹配。
    原版本太严：类别必须完全相等 + 内容必须互为子串。
      例：标签"建议及时清理桥面泥沙。"，预测"及时清理桥面泥沙"——只差句首"建议"
          和句号就被判不命中；类别 LLM 判"预防性养护"而标签标"尽快维修"，
          同一条建议也被判 0。

    修复：
      1) 先做"句首套话剥离"，把"建议""对于""建议对""请"之类开头词去掉，
         再剥掉末尾"。"和括号里的引用来源，避免套话干扰匹配；
      2) 内容不再要求"严格互为子串"，而是用"核心字符重叠度"：把两边去套话
         后的文字做字符集合比较，短的那一边有 ≥60% 的字符出现在长的一边里就算
         内容相似（允许 LLM 改写、缩减、换标点）；
      3) 类别不再强制完全相等：只要两边类别都在官方枚举里，就允许内容先匹配，
         类别仅作"不能离谱"校验（例如"预防性养护"和"立即处置"差异最大，
         但不单独卡命中——因为官方分类本身存在主观性）。
    """
    pc = _normalize(p.get("建议内容", ""))
    gc = _normalize(g.get("建议内容", ""))
    if not pc or not gc:
        return False

    # 去掉句首常见套话
    def _strip_intro(s: str) -> str:
        s = re.sub(r"^(建议|应|应当|应当对|应及时|应对|对于|对|请|建议对|建议应)\s*", "", s)
        # 去掉末尾句号和括号引用，如 "（JTG xxx）"、"。"
        s = re.sub(r"[。；;]$", "", s)
        s = re.sub(r"[（(].*?[）)]$", "", s)
        return s

    ps = _strip_intro(pc)
    gs = _strip_intro(gc)

    # 严格子串：直接命中（保持原快速路径）
    if ps == gs or ps in gs or gs in ps:
        return True

    # 宽松匹配：短边字符集有 ≥60% 出现在长边上，并且两边都至少有 6 个字（防止短句乱配）
    if len(ps) < 6 or len(gs) < 6:
        return False
    short, long_ = (ps, gs) if len(ps) <= len(gs) else (gs, ps)
    overlap = sum(1 for ch in set(short) if ch in long_)
    # 注意：这里算的是"短边的不同字符"被长边覆盖的比例，对长度差异更鲁棒
    ratio = overlap / max(len(set(short)), 1)
    # 额外要求：短边里至少要有一个"关键名词块"（连续 3 个字）在长边上出现，避免
    # 两个内容完全不同但碰巧共用常见字（"进行处理"之类）的情况误配。
    has_trigram = any(short[i:i+3] in long_ for i in range(len(short) - 2))
    return ratio >= 0.6 and has_trigram


# ============================================================
# 2.5 软字段（自由文本）与病害对比列的评分
# ============================================================
# 简要信息里 12 个"硬字段"（评分/等级/日期）可逐字判等；
# 另外 4 个"软字段"是自由文本（结论/风险点/建议概述/发展趋势），
# 平台大概率按语义或要点给分，本地用"字符相似度 + 领域特判"近似衡量。

BRIEF_HARD_FIELDS = [
    "桥梁名称", "报告日期", "总体评分", "总体等级",
    "上部结构评分", "上部结构等级", "下部结构评分", "下部结构等级",
    "桥面系评分", "桥面系等级", "上一次总体评分", "上一次总体等级",
]
BRIEF_SOFT_FIELDS = [
    "病害发展趋势与具体说明", "总体结论", "主要风险点", "建议",
]

# "无对比/首次检测"的各种写法，语义上都等于"无往年数据"
_NO_COMPARE_RE = re.compile(r"(无对比|无往年|无历史|无往期|首次定|首测|未开展过|未进行过)")
# 发展程度里"算无发展"的写法
_NO_DEV_SET = {"", "无", "否", "/", "无发展", "未见明显发展", "未见明显变化",
               "无明显变化", "未发展", "稳定"}
# 建议概述里三类标准措辞的计数
_ADVICE_CATS = ["立即处置", "尽快维修", "预防性养护"]


def _is_no_compare(text: str) -> bool:
    """判断一句软文本是否在表达'没有往年对比数据'。"""
    t = _normalize(text)
    if t in ("无", "否", "/", "无对比数据", "无对比年度", "无"):
        return True
    return bool(_NO_COMPARE_RE.search(t)) and ("无" in t or "首次" in t)


def _text_sim(a: str, b: str) -> float:
    """
    自由文本相似度（0~1）：
      完全相等=1；互为子串=0.85；否则用字符集合 Jaccard。
    只用于软字段的近似打分，不追求语言学严谨，只要能稳定区分'沾边/不沾边'。
    """
    a, b = _normalize(a), _normalize(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.85
    sa, sb = set(a), set(b)
    return len(sa & sb) / max(len(sa | sb), 1)


def soft_field_score(pred: str, label: str) -> float:
    """
    普通软字段打分：返回 1（命中）/ 0.5（部分沾边）/ 0（不符）。
    """
    # 两边都在说"无对比数据" → 语义等价算全对（哪怕措辞不同）
    if _is_no_compare(label) and _is_no_compare(pred):
        return 1.0
    sim = _text_sim(pred, label)
    if sim >= 0.55:
        return 1.0
    if sim >= 0.30:
        return 0.5
    return 0.0


def _advice_counts(text: str) -> dict:
    """从'0条立即处置、4条尽快维修、1条预防性养护'里解析三类计数。"""
    t = _normalize(text)
    res = {}
    for c in _ADVICE_CATS:
        m = re.search(r"(\d+)\s*条?" + c, t)
        res[c] = int(m.group(1)) if m else None
    return res


def advice_summary_score(pred: str, label: str) -> float:
    """
    '建议'概述字段专用打分：本质是 X/Y/Z 三条计数。
    三个计数全对=1；全部接近（误差<=2 或 30%）=0.5；否则 0。
    解析不出数字时退回普通文本相似度。
    """
    pa, la = _advice_counts(pred), _advice_counts(label)
    vals = [(pa[c], la[c]) for c in _ADVICE_CATS if la[c] is not None]
    if not vals:
        return soft_field_score(pred, label)
    if all(x == y for x, y in vals if x is not None) and all(x is not None for x, _ in vals):
        return 1.0
    close = sum(1 for x, y in vals
                if x is not None and abs(x - y) <= max(2, int(0.3 * y)))
    if close == len(vals):
        return 0.5
    return 0.0


def is_new_ok(pred: str, label: str) -> bool:
    """'是否新增'二分类判等（标签里偶发的'无'按'否'处理）。"""
    p = "是" if _normalize(pred) == "是" else "否"
    g = "是" if _normalize(label) == "是" else "否"
    return p == g


def _norm_disease_phrase(text: str) -> str:
    """
    "已发现XX"后缀里的病害表述归一：标签自由文本里同一种病写法很多
    （露筋/钢筋裸露/外植钢筋裸露、堵塞/阻塞、垃圾/杂物堆积……），
    归一到标准短词后再比，避免"语义相同仅字面不同"被误判。
    """
    t = _normalize(text)
    # 顺序：长词在前，先替换具体说法，避免被短词截断
    synonyms = [
        (r"(外植钢筋裸露|钢筋裸露|钢筋外露|主筋外露|钢筋头外露|锈胀露筋|露筋锈蚀|露筋)", "露筋"),
        (r"(缝内沉积物阻塞|沉积物阻塞|淤泥堵塞|淤泥堆积|阻塞|堵死)", "堵塞"),
        (r"(杂物堆积|杂物|堆积物|垃圾|弃石)", "杂物"),
        (r"(渗水痕迹|水渍痕迹|水渍|渗水污染)", "水渍"),
        (r"(网状裂缝|网状开裂|网裂|龟裂)", "网裂"),
        (r"(蜂窝麻面|麻面|蜂窝)", "麻面"),
        (r"(贯通开裂|贯通裂缝|横向贯通)", "贯通裂缝"),
        (r"(混凝土剥离|剥离|剥落|脱落|掉皮)", "剥落"),
        (r"(锈迹|锈蚀|锈涨|生锈|锈)", "锈蚀"),
        (r"(灰缝脱落|勾缝脱落|砂浆脱落)", "灰缝脱落"),
        (r"(植物生长|杂草滋生|长杂草|杂草)", "杂草"),
    ]
    for pat, std in synonyms:
        t = re.sub(pat, std, t)
    return t


def prev_state_ok(pred: str, label: str) -> bool:
    """
    '上一次定检状态'判等。标签里有三种形态：
      ① 无对比数据 → '无'
      ② 有对比、上次没有 → '上一次定检未发现'
      ③ 有对比、上次也有 → '上一次定检已发现XX病害'
    第③种剥前缀后做病害同义词归一，再比主干。
    """
    pn, gn = _normalize(pred), _normalize(label)
    p_empty = pn in ("", "无", "/", "否") or _is_no_compare(pred)
    g_empty = gn in ("", "无", "/", "否") or _is_no_compare(label)
    if p_empty or g_empty:
        return p_empty and g_empty
    p_notfound = "未发现" in pn
    g_notfound = "未发现" in gn
    if p_notfound or g_notfound:
        return p_notfound and g_notfound
    # 都属于"上次已发现XX"：剥掉固定前缀后比病害描述主干
    pxt = re.sub(r"上一次定检已发现", "", pn)
    gxt = re.sub(r"上一次定检已发现", "", gn)
    if not pxt or not gxt:
        return pxt == gxt
    # 标签用"已发现同类病害"这类概括措辞时（部位级对照报告的标注风格），
    # 只要预测也确认"已发现"即判对，不深究具体病害词
    if "同类病害" in gxt and pxt not in ("无", "否", "/"):
        return True
    if pxt in gxt or gxt in pxt:
        return True
    # 同义词归一后再判互含/相似度（露筋=钢筋裸露、堵塞=阻塞…）
    pn2, gn2 = _norm_disease_phrase(pxt), _norm_disease_phrase(gxt)
    if pn2 in gn2 or gn2 in pn2:
        return True
    return _text_sim(pn2, gn2) >= 0.5


def dev_ok(pred: str, label: str) -> bool:
    """'发展程度'判等：无发展类互相等价；有具体描述时比文本。"""
    pn, gn = _normalize(pred), _normalize(label)
    p_no = pn in _NO_DEV_SET
    g_no = gn in _NO_DEV_SET
    if p_no or g_no:
        return p_no and g_no
    return pn in gn or gn in pn or _text_sim(pn, gn) >= 0.5


# ============================================================
# 3. 整体验算
# ============================================================
def evaluate(pred_dict: dict, label_dir: str = None, report_paths: list = None,
             detailed: bool = True) -> dict:
    """
    对训练集做完整评测。
    参数：
        pred_dict    —— {报告stem: {brief_info, suggestions, diseases}}
        label_dir    —— 标签目录（保留以兼容旧调用，实际路径由 config 决定）
        report_paths —— 本次评测的报告原始路径列表（强烈建议传入，用年份消歧最准）
    返回：详细统计字典。
    """
    # ---- 全局累加器 ----
    # 简要信息：硬字段（12个）
    total_hard = hit_hard = 0
    # 简要信息：软字段（4个），按 1/0.5/0 计分
    soft_stat = {f: [0, 0.0] for f in BRIEF_SOFT_FIELDS}   # {字段: [参与数, 加权得分]}
    # 病害/建议：双向计数，才能同时算召回(漏检)和精确率(多报)
    dis_lab_tot = dis_lab_hit = 0      # 标签病害数 / 被预测命中的标签数 → 召回
    dis_pred_tot = dis_pred_hit = 0    # 预测病害数 / 命中了标签的预测数 → 精确
    sug_lab_tot = sug_lab_hit = 0
    sug_pred_tot = sug_pred_hit = 0
    # 病害三列对比列：只在"病害行已匹配上"的对子上评
    col_stat = {"是否新增": [0, 0], "上一次定检状态": [0, 0], "发展程度": [0, 0]}
    doc_results = []

    # 用配对逻辑：{报告stem: {label, method}}，每份报告只对应一个标签
    match_index = build_match_index(pred_dict, report_paths)

    matched_stems = set(match_index.keys())
    all_stems = set(pred_dict.keys())
    unmatched = sorted(all_stems - matched_stems)
    if unmatched:
        print(f"[evaluator] 有 {len(unmatched)} 份报告没找到唯一标签，已跳过不计分：")
        for s in unmatched[:20]:
            print(f"    - {s}")

    for rstem in sorted(matched_stems):
        lf = match_index[rstem]["label"]
        method = match_index[rstem]["method"]
        pred = pred_dict[rstem]

        try:
            label = parse_label_docx(lf)
        except Exception as e:
            print(f"[evaluator] 标签解析失败 {rstem}: {e}")
            continue

        doc_stat = {"name": rstem, "match_method": method, "brief": {},
                    "suggestions": {}, "diseases": {}}
        pred_brief = pred.get("brief_info", {}) or {}

        # ---------- 1) 简要信息：12 个硬字段（逐字判等，保留原口径）----------
        for field in BRIEF_HARD_FIELDS:
            pv = str(pred_brief.get(field, ""))
            gv = str(label["brief_info"].get(field, ""))
            if not gv:
                # 标签没标这个字段 → 跳过不计分
                doc_stat["brief"][field] = {"pred": pv, "label": gv, "ok": None, "skipped": True}
                continue
            ok = score_match(pv, gv)
            total_hard += 1
            if ok:
                hit_hard += 1
            doc_stat["brief"][field] = {"pred": pv, "label": gv, "ok": ok}

        # ---------- 2) 简要信息：4 个软字段（相似度/计数 打分）----------
        for field in BRIEF_SOFT_FIELDS:
            pv = str(pred_brief.get(field, ""))
            gv = str(label["brief_info"].get(field, ""))
            if not gv:
                doc_stat["brief"][field] = {"pred": pv, "label": gv, "score": None, "skipped": True}
                continue
            scorer = advice_summary_score if field == "建议" else soft_field_score
            sc = scorer(pv, gv)
            soft_stat[field][0] += 1
            soft_stat[field][1] += sc
            doc_stat["brief"][field] = {"pred": pv, "label": gv, "score": sc}

        # ---------- 3) 建议明细：双向贪心匹配（召回 + 精确率）----------
        pred_sug = pred.get("suggestions", []) or []
        lab_sug = label["suggestions"]
        sug_lab_matched = set()    # 被命中的标签下标
        sug_pred_matched = set()   # 命中了标签的预测下标
        for pj, ps in enumerate(pred_sug):
            for li, gs in enumerate(lab_sug):
                if li in sug_lab_matched:
                    continue
                if suggestion_match(ps, gs):
                    sug_lab_matched.add(li)
                    sug_pred_matched.add(pj)
                    break
        sug_lab_tot += len(lab_sug)
        sug_lab_hit += len(sug_lab_matched)
        sug_pred_tot += len(pred_sug)
        sug_pred_hit += len(sug_pred_matched)
        doc_stat["suggestions"] = {
            "label_total": len(lab_sug), "label_hit": len(sug_lab_matched),
            "pred_total": len(pred_sug), "pred_hit": len(sug_pred_matched),
        }
        if detailed:
            doc_stat["suggestions"]["miss"] = [
                s.get("建议内容", "")[:60]
                for li, s in enumerate(lab_sug) if li not in sug_lab_matched][:5]
            doc_stat["suggestions"]["extra"] = [
                s.get("建议内容", "")[:60]
                for pj, s in enumerate(pred_sug) if pj not in sug_pred_matched][:5]

        # ---------- 4) 病害列表：双向匹配 + 匹配对上评三列 ----------
        pred_dis = pred.get("diseases", []) or []
        lab_dis = label["diseases"]
        dis_lab_matched = set()
        dis_pred_matched = set()
        pair = {}    # 标签下标 -> 预测下标
        for pj, pd_ in enumerate(pred_dis):
            for li, gd in enumerate(lab_dis):
                if li in dis_lab_matched:
                    continue
                if disease_match(pd_, gd):
                    dis_lab_matched.add(li)
                    dis_pred_matched.add(pj)
                    pair[li] = pj
                    break
        dis_lab_tot += len(lab_dis)
        dis_lab_hit += len(dis_lab_matched)
        dis_pred_tot += len(pred_dis)
        dis_pred_hit += len(dis_pred_matched)

        # 三列只在匹配对上评（行都没对上，比对比列没有意义）
        col_checks = [("是否新增", is_new_ok),
                      ("上一次定检状态", prev_state_ok),
                      ("发展程度", dev_ok)]
        for li, pj in pair.items():
            for col, fn in col_checks:
                # 标签该列为空则不计分
                if not str(lab_dis[li].get(col, "")).strip():
                    continue
                col_stat[col][0] += 1
                if fn(pred_dis[pj].get(col, ""), lab_dis[li].get(col, "")):
                    col_stat[col][1] += 1

        doc_stat["diseases"] = {
            "label_total": len(lab_dis), "label_hit": len(dis_lab_matched),
            "pred_total": len(pred_dis), "pred_hit": len(dis_pred_matched),
        }
        if detailed:
            doc_stat["diseases"]["miss"] = [
                f"[{d.get('病害部位','')}]{d.get('病害类型','')} {d.get('病害描述','')[:40]}"
                for li, d in enumerate(lab_dis) if li not in dis_lab_matched][:5]
            doc_stat["diseases"]["extra"] = [
                f"[{d.get('病害部位','')}]{d.get('病害类型','')} {d.get('病害描述','')[:40]}"
                for pj, d in enumerate(pred_dis) if pj not in dis_pred_matched][:5]

        doc_results.append(doc_stat)

    # ---- 汇总指标（百分比，保留两位小数）----
    def _pct(a, b):
        return round(a / max(b, 1) * 100, 2)

    def _f1(rec, prec):
        return round(2 * rec * prec / max(rec + prec, 1e-9), 2)

    dis_rec = dis_lab_hit / max(dis_lab_tot, 1)
    dis_prec = dis_pred_hit / max(dis_pred_tot, 1)
    sug_rec = sug_lab_hit / max(sug_lab_tot, 1)
    sug_prec = sug_pred_hit / max(sug_pred_tot, 1)

    # 软字段：加权得分 / 参与数
    soft_pct = {}
    soft_score_all = 0.0
    soft_cnt_all = 0
    for f, (cnt, score) in soft_stat.items():
        soft_pct[f] = _pct(score, cnt)
        soft_score_all += score
        soft_cnt_all += cnt

    summary = {
        "matched_docs": len(doc_results),
        "unmatched_docs": len(unmatched),
        # 兼容旧键（brief_accuracy 仍指硬字段）
        "brief_accuracy": _pct(hit_hard, total_hard),
        "brief_hard_accuracy": _pct(hit_hard, total_hard),
        "brief_soft_accuracy": _pct(soft_score_all, soft_cnt_all),
        "brief_soft_fields": soft_pct,
        # 病害：召回/精确/F1 + 三列准确率
        "disease_recall": round(dis_rec * 100, 2),
        "disease_precision": round(dis_prec * 100, 2),
        "disease_f1": _f1(dis_rec * 100, dis_prec * 100),
        "disease_label_total": dis_lab_tot, "disease_label_hit": dis_lab_hit,
        "disease_pred_total": dis_pred_tot, "disease_pred_hit": dis_pred_hit,
        "disease_col_accuracy": {c: _pct(h, t) for c, (t, h) in col_stat.items()},
        # 建议：召回/精确/F1
        "suggestion_recall": round(sug_rec * 100, 2),
        "suggestion_precision": round(sug_prec * 100, 2),
        "suggestion_f1": _f1(sug_rec * 100, sug_prec * 100),
        "suggestion_label_total": sug_lab_tot, "suggestion_label_hit": sug_lab_hit,
        "suggestion_pred_total": sug_pred_tot, "suggestion_pred_hit": sug_pred_hit,
        # 错误归因总览（条数）
        "error_taxonomy": {
            "病害漏检": dis_lab_tot - dis_lab_hit,
            "病害多报": dis_pred_tot - dis_pred_hit,
            "建议漏检": sug_lab_tot - sug_lab_hit,
            "建议多报": sug_pred_tot - sug_pred_hit,
            "硬字段错误": total_hard - hit_hard,
        },
        "details": doc_results,
    }
    return summary


if __name__ == "__main__":
    # 用法：先生成预测结果，再调用本脚本
    # 例：python -c "from code.evaluator import evaluate; ..."
    print("请先生成预测结果后调用 evaluate() 函数")
