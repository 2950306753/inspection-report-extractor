# -*- coding: utf-8 -*-
"""
docx 报告解析器
================
作用：把一份检测报告 docx 拆解成结构化数据，供后续所有模块使用。
输出三样东西：
  ① blocks —— 按文档顺序排列的"内容块"列表（文本段 or 表格），
              每块都带元数据（章节号、在文档中的序号）；
  ② tables —— 所有表格的标准化二维数组（已处理合并单元格）；
  ③ meta   —— 文档级信息（文件名、推测的桥梁名/报告日期等）。

技术要点（小白版）：
  python-docx 默认把段落和表格分开存放，直接读会丢失"谁在前谁在后"
  的信息。我们从文档的 XML 正文里按顺序遍历，才能把段落和表格
  按真实排版顺序串起来——这样才知道每张表属于哪个章节。
"""

import os
import re
import json
import hashlib

from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

from code.config import PARSED_CACHE_DIR


# ------------------------------------------------------------
# 主入口：解析一份 docx，返回结构化字典（带缓存）
# ------------------------------------------------------------
def parse_docx(docx_path: str, use_cache: bool = True) -> dict:
    """
    解析一份 docx 报告。

    参数：
        docx_path —— docx 文件路径
        use_cache —— 是否使用缓存（解析过的文件直接从 json 读，秒出）

    返回：dict，结构如下：
        {
          "doc_name": "文件名（不含扩展名）",
          "file_path": "原始文件路径",
          "blocks": [ {"type": "text"/"table", ...}, ... ],
          "tables": [ {"index": 0, "section": "所属章节", "header": [...], "rows": [[...]]}, ... ],
        }
    """
    cache_file = _cache_path_for(docx_path)
    if use_cache and os.path.exists(cache_file):
        with open(cache_file, "r", encoding="utf-8") as f:
            cached = json.load(f)
        # 缓存版本检查：含 layout 字段的才是"支持单表排版兜底"的新版缓存；
        # 旧缓存（无 layout）自动作废重算，让老的人行天桥报告升级出正文。
        if isinstance(cached, dict) and "layout" in cached:
            return cached

    doc = Document(docx_path)

    blocks = []   # 按顺序的所有内容块
    tables = []   # 所有表格的标准化数据
    current_section = ""   # 当前所处的章节标题（用于给后面的块打标签）

    # —— 按文档真实顺序遍历段落和表格 ——
    for element in _iter_block_items(doc):
        if isinstance(element, Paragraph):
            text = _clean_text(element.text)
            if not text:
                continue
            # 判断这个段落是不是"章节标题"（比如 "5.2 桥面系检查"）
            if _is_heading(element, text):
                current_section = text
            blocks.append({
                "type": "text",
                "text": text,
                "section": current_section,
            })

        elif isinstance(element, Table):
            grid = _table_to_grid(element)   # 转成干净的二维数组
            if not grid:
                continue
            table_info = {
                "index": len(tables),          # 表格在文档中的序号
                "section": current_section,    # 表格所属章节
                "header": grid[0],             # 表头行
                "rows": grid[1:],              # 数据行（不含表头）
            }
            tables.append(table_info)
            # 表格也作为一个块放进 blocks，保持文档顺序
            blocks.append({
                "type": "table",
                "table_index": len(tables) - 1,
                "section": current_section,
            })

    result = {
        "doc_name": os.path.splitext(os.path.basename(docx_path))[0],
        "file_path": docx_path,
        "blocks": blocks,
        "tables": tables,
        "layout": "normal",
    }

    # —— 特殊排版兜底：整篇内容都排在"一张大表格"里的老报告 ——
    # 典型：某检测机构的人行天桥模板，python-docx 读出来 0 个正文段落、
    # 只有一张 35~47 行的大表，正文（检测结果/照片说明/处理意见）全在
    # 单元格内换行里。不兜底则正文全部丢失，后续抽不到任何病害和建议。
    n_text = len([b for b in blocks if b["type"] == "text"])
    if n_text < 5:
        expanded = _expand_big_table_cells(tables)
        if expanded:
            blocks.extend(expanded)
            result["layout"] = "single_table"

    # 写入缓存（json 格式，下次直接读）
    with open(cache_file, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False)
    return result


# 大表兜底的判定门槛：正文段落几乎没有 + 表格至少这么多行
_BIG_TABLE_MIN_ROWS = 15
# 封面/标签类短文本（不是正文，展开时丢弃）
_COVER_LABELS = {
    "委托单位(Client)", "地址(ADD)", "工程名称/(Name of engineering)",
    "工程地点/(Place of engineering)", "检验日期/（Sampling date）",
    "电   话（Tel）", "电话（Tel）", "目  录", "目录",
    "桥梁概况", "检测依据", "检测结果", "安全性评估", "评估结论", "处理意见",
}


def _expand_big_table_cells(tables: list) -> list:
    """
    单表排版兜底：把超大表格单元格里的文字逐行展开成虚拟"正文块"。

    处理细节（小白版）：
    - 单元格里本来就有换行（"照片4.2-2 栏杆良好\\n照片4.2-3 梯道良好"），
      按换行拆开，每条照片说明单独成块；
    - 合并单元格在 _table_to_grid 已按行去重，这里再做一次全局去重，
      防止封面信息在不同行反复出现；
    - 封面字段标签（"委托单位""检验依据"这类短标题）和"本页以下无正文"
      没有信息量，丢掉；
    - 顺手按章节编号给展开的块标 section（"4.2 外观病害检查"……）。
    """
    big = [t for t in (tables or [])
           if len(t["rows"]) + 1 >= _BIG_TABLE_MIN_ROWS]
    if not big:
        return []

    text_blocks = []
    seen = set()
    current_section = ""
    for t in big:
        all_rows = [t["header"]] + t["rows"]
        for row in all_rows:
            for cell in row:
                for ln in (cell or "").split("\n"):
                    ln = ln.strip()
                    if not ln or ln in seen:
                        continue
                    if ln in _COVER_LABELS or "本页以下无正文" in ln:
                        continue
                    # 短到只有几个字、又没有句读和数字的，基本是栏目标签 → 丢
                    if len(ln) < 8 and not re.search(r"[，。；、0-9]", ln):
                        continue
                    seen.add(ln)
                    # 识别章节号（"4.2 外观病害检查"），给后续块归属章节
                    if len(ln) <= 40:
                        for pat in _HEADING_PATTERNS:
                            if pat.match(ln):
                                current_section = ln
                                break
                    text_blocks.append({
                        "type": "text",
                        "text": ln,
                        "section": current_section,
                    })
    return text_blocks


# ------------------------------------------------------------
# 按文档顺序遍历段落与表格（核心技巧）
# ------------------------------------------------------------
def _iter_block_items(doc):
    """
    按文档真实排版顺序，依次 yield 出 Paragraph 和 Table 对象。
    原理：docx 内部是 XML，正文 <w:body> 下段落是 <w:p>、表格是 <w:tbl>，
         按 XML 子元素的顺序遍历即可还原排版顺序。
    """
    from docx.oxml.ns import qn
    body = doc.element.body
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            yield Paragraph(child, doc)
        elif child.tag == qn("w:tbl"):
            yield Table(child, doc)


# ------------------------------------------------------------
# 表格 → 干净的二维数组（处理合并单元格）
# ------------------------------------------------------------
def _table_to_grid(table) -> list:
    """
    把 docx 表格转成二维字符串数组。
    坑点：docx 里"合并单元格"会被 python-docx 重复读出同样内容，
         比如一行 7 个格子可能实际只有 2 个逻辑单元格。
         我们用"连续去重"来还原：相邻格子内容完全一样且属于同一合并区域时只留一份。

    这里采用稳妥策略：以"单元格的 XML 对象 id"判断是否同一个格子，
    同一个格子在一行里出现多次说明是横向合并，只保留第一次。
    """
    grid = []
    for row in table.rows:
        row_values = []
        seen_cell_ids = set()
        try:
            cells = list(row.cells)
        except (ValueError, IndexError):
            # 畸形合并单元格（gridSpan/vMerge 越界）的行：直接从 XML 的 tc
            # 元素抢救文本，不让整份报告解析失败。
            row_values.extend(
                _clean_text("".join(tc.itertext()))
                for tc in row._tr.tc_lst)
            if any(v for v in row_values):
                grid.append(row_values)
            continue
        for cell in cells:
            cell_id = id(cell._tc)   # _tc 是单元格的 XML 节点，同一合并格 id 相同
            if cell_id in seen_cell_ids:
                continue             # 这个格子是前面格子的"合并重复"，跳过
            seen_cell_ids.add(cell_id)
            row_values.append(_clean_text(cell.text))
        # 整行全空的行直接丢弃
        if any(v for v in row_values):
            grid.append(row_values)
    return grid


# ------------------------------------------------------------
# 文本清洗
# ------------------------------------------------------------
def _clean_text(text: str) -> str:
    """
    清洗文本：
      - 去掉不可见的特殊空格（\\xa0 等，Word 里很常见）
      - 把连续空白压缩成一个空格
      - 去掉首尾空白
    """
    if not text:
        return ""
    text = text.replace("\xa0", " ").replace("\u3000", " ")
    text = re.sub(r"[ \t]+", " ", text)
    # 保留换行，但去掉每行首尾空格、去掉空行
    lines = [ln.strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    return "\n".join(lines).strip()


# ------------------------------------------------------------
# 判断段落是不是章节标题
# ------------------------------------------------------------
# 匹配常见编号标题："1"、"1.1"、"5.2.1"、"（1）"、"一、" 开头的短句
_HEADING_PATTERNS = [
    re.compile(r"^\d+(\.\d+){0,3}\s*\S"),          # 1 / 1.1 / 5.2.1 xxx
    re.compile(r"^（[一二三四五六七八九十\d]+）"),    # （1）xxx / （一）xxx
    re.compile(r"^[一二三四五六七八九十]+、"),       # 一、xxx
]


def _is_heading(paragraph, text: str) -> bool:
    """
    综合两个信号判断是否为标题：
      ① Word 样式名里带 Heading/标题（作者用了样式的情况）
      ② 文本以章节编号开头且不长（作者没设样式，纯手打编号的情况）
    """
    style_name = (paragraph.style.name or "") if paragraph.style else ""
    if ("Heading" in style_name or "标题" in style_name) and len(text) <= 60:
        return True
    if len(text) <= 50:   # 标题一般都短，正文不会只有几个字
        for pat in _HEADING_PATTERNS:
            if pat.match(text):
                return True
    return False


# ------------------------------------------------------------
# 缓存路径
# ------------------------------------------------------------
def _cache_path_for(docx_path: str) -> str:
    """按文件完整路径生成唯一缓存 json 文件名（同名文件不冲突）。"""
    fingerprint = hashlib.md5(os.path.abspath(docx_path).encode("utf-8")).hexdigest()[:10]
    safe_base = "".join(c if c not in '\\/:*?"<>|' else "_"
                        for c in os.path.splitext(os.path.basename(docx_path))[0])
    return os.path.join(PARSED_CACHE_DIR, f"{safe_base}_{fingerprint}.json")
